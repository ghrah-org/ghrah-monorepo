"""在四百万和一千万 Token 窗口验证自动压缩水位和超窗拒绝。"""

import sqlite3
import sys
from contextlib import closing

import pytest
from agentconf import AgentsConfig
from agentconf.models.capability_profile import CapabilityProfile
from aiohttp import web
from ghrah.legacy.agents.service.branch_context_observations import COMPACTION_WATERMARK
from ghrah.project_runtime.endpoint_token_budget import EndpointTokenLimits
from project_execution_fixture import model_edition
from test_project_execution import _create_agent, _edition, _wait_delivery

_MODELS = [
    pytest.param("subq-savant-1.4", 4_194_304, 2_516_583, id="subq-savant-1.4"),
    pytest.param("future-10m", 10_000_000, 6_000_000, id="future-10m"),
]
_AGENT = "project/project-agent-"


def _register_model(database, name, window):
    with AgentsConfig(database) as config:
        profile = config.catalog_create(
            CapabilityProfile(
                model_key=f"local/{name}", display_name=name, max_context_length=window
            )
        )
        config.create_model_endpoint(
            "test-provider", name, name, "openai.responses", capabilities_key=profile.model_key
        )
        return config.resolve_model_endpoint(name)


@pytest.mark.parametrize(("name", "window", "soft_input"), _MODELS)
def test_quarter_output_reserve_at_soft_and_hard_boundaries(tmp_path, name, window, soft_input):
    database = tmp_path / "agentconf.db"
    with AgentsConfig(database) as config:
        config.create_provider("test-provider", "openai", "http://127.0.0.1/v1")
    endpoint = _register_model(database, name, window)
    assert EndpointTokenLimits.resolve(endpoint) == EndpointTokenLimits(
        window, 2_048, responses=True
    )
    output = window // 4
    limits = EndpointTokenLimits.resolve(endpoint, output_override=output)
    assert limits == EndpointTokenLimits(window, output, responses=True)
    message = {"role": "user", "text": ""}
    request = {"messages": [message]}
    overhead = limits.measure(request, None).estimated_input_tokens
    hard_input = window - output
    for size, should_compact, fits in (
        (soft_input - 1, False, True),
        (soft_input, True, True),
        (hard_input, True, True),
        (hard_input + 1, True, False),
    ):
        message["text"] = "a" * (size - overhead)
        budget = limits.measure(request, None)
        assert budget.estimated_input_tokens == size
        assert budget.near_limit(COMPACTION_WATERMARK) is should_compact
        assert budget.fits_model_context is fits


@pytest.mark.skipif(sys.platform != "linux", reason="多 MiB 的模型历史经 Linux 共享映射传输")
@pytest.mark.parametrize(("name", "window", "soft_input"), _MODELS)
async def test_large_room_history_compacts_then_refuses_overflow(
    tmp_path, name, window, soft_input
):
    output = window // 4
    dialogues = []
    summaries = []

    async def infer(request):
        body = await request.json()
        assert body["model"] == name and body["max_output_tokens"] == output
        if body.get("instructions", "").startswith("压缩以下已完成的对话"):
            summaries.append(body["input"][-1]["content"])
            reply = "保留早期决定"
        else:
            prompt = body["input"][-1]["content"]
            dialogues.append(prompt)
            reply = "a" * (window // 5) if prompt.startswith("填充") else "收到"
        return web.json_response(
            {"output": [{"type": "message", "content": [{"type": "output_text", "text": reply}]}]}
        )

    app = web.Application(client_max_size=window)
    app.router.add_post("/v1/responses", infer)
    runner = web.AppRunner(app)
    await runner.setup()
    try:
        await web.TCPSite(runner, "127.0.0.1", 0).start()
        manifest = model_edition(tmp_path, runner.addresses[0][1])
        _register_model(tmp_path / "agentconf.db", name, window)
        database = tmp_path / "core/core.sqlite3"
        async with _edition(manifest, {}) as call:
            agent, ((room, branch), _) = await _create_agent(call, None)
            scope = {**agent, "room_id": room.room_id, "branch_id": branch.branch_id}
            snapshot = await call(_AGENT + "branch-configuration", scope)
            await call(
                _AGENT + "branch-configure",
                {
                    **scope,
                    "request_id": "quarter-output",
                    "expected_head": snapshot["head_node_id"],
                    "configuration": {
                        **snapshot["configuration"],
                        "model_endpoint": name,
                        "model_options": {"max_output_tokens": output},
                    },
                },
            )
            await call(_AGENT + "start", agent)

            async def send(prompt, state="completed"):
                receipt = await call(
                    "/api/project-room/messages",
                    {**scope, "client_request_id": str(len(dialogues)), "text": prompt},
                )
                (delivery,) = receipt["deliveries"]
                return await _wait_delivery(database, delivery["delivery_id"], state)

            # 短历史可以摘要，最近四轮的大回复保留原文。三份填充越过软水位，四份越过硬上限。
            for index in range(4):
                await send(f"早期决定{index}" + "x" * 256)
            for index in range(3):
                await send(f"填充{index}")
            assert not summaries
            before = await call(_AGENT + "branch-compaction-status", scope)
            assert before["automatic"] is None
            assert before["budget"]["estimated_input_tokens"] < soft_input
            turn = await send("填充3")
            status = await call(_AGENT + "branch-compaction-status", scope)
            assert len(summaries) == 1 and "早期决定0" in summaries[0]
            assert status["automatic"] == {"turn_id": turn, "state": "compacted", "reason": None}
            budget = status["budget"]
            assert budget["ipc_limit_bytes"] is None
            assert budget["reserved_output_tokens"] == output
            assert soft_input <= budget["estimated_input_tokens"] <= window - output

            failed = await send("超过硬上限", "failed")
            with closing(sqlite3.connect(database)) as db:
                (error,) = db.execute(
                    "SELECT error FROM deliveries JOIN turns USING(delivery_id) WHERE turn_id = ?",
                    (failed,),
                ).fetchone()
            assert error == "MODEL_CONTEXT_BUDGET_EXCEEDED"
            assert "超过硬上限" not in dialogues
    finally:
        await runner.cleanup()
