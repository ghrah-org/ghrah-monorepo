"""独立摘要端点的长历史、触发策略和正式请求预算。"""

import asyncio
import json
import sys

import pytest
from aiohttp import web
from ghrah.legacy.validation import encoded_size
from project_execution_fixture import model_edition
from test_large_context_backpressure import _register_model
from test_managed_tool_compaction import _READ
from test_project_execution import _create_agent, _edition, _wait_delivery

_AGENT = "project/project-agent-"


@pytest.mark.skipif(sys.platform != "linux", reason="长回复使用共享映射")
@pytest.mark.parametrize("scenario", ["auto", "overflow", "manual", "small", "incomplete"])
async def test_summary_endpoint_and_budget_are_independent(tmp_path, scenario):
    dialogues, summaries = [], []
    managed = scenario == "overflow"
    first = "a" * (27947 if managed else 27919)
    summary = "S" * 4001

    async def dialogue(request):
        body = await request.json()
        dialogues.append(body)
        text = first if len(dialogues) == 1 else "b" * 8500
        return web.json_response({"choices": [{"message": {"content": text}}]})

    async def summarize(request):
        body = await request.json()
        summaries.append(body)
        return web.json_response(
            {
                "status": "incomplete" if scenario == "incomplete" else "completed",
                "output": [
                    {"type": "message", "content": [{"type": "output_text", "text": summary}]}
                ],
            }
        )

    app = web.Application()
    app.router.add_post("/v1/chat/completions", dialogue)
    app.router.add_post("/v1/responses", summarize)
    runner = web.AppRunner(app)
    await runner.setup()
    try:
        await web.TCPSite(runner, "127.0.0.1", 0).start()
        manifest = model_edition(tmp_path, runner.addresses[0][1])
        _register_model(
            tmp_path / "agentconf.db", "summarizer", 12000 if scenario == "small" else 38000
        )
        database = tmp_path / "core/core.sqlite3"
        async with _edition(manifest, {}) as call:
            agent, ((room, branch), _) = await _create_agent(call, None)
            scope = {**agent, "room_id": room.room_id, "branch_id": branch.branch_id}
            await call(_AGENT + "start", agent)
            if managed:
                await call(_AGENT + "ability-grant", {**agent, "ref": _READ})
                await call(_AGENT + "ability-bind", {**agent, "ref": _READ, "name": "branch_info"})
            snapshot = await call(_AGENT + "branch-configuration", scope)
            options = {
                "context_window_tokens": 88000 if scenario in ("manual", "overflow") else 80000,
                "max_output_tokens": 20000,
                "compaction_max_output_tokens": 6000,
                "compaction_model_endpoint": "summarizer",
                "compaction_mode": scenario if scenario in ("manual", "overflow") else "auto",
            }
            await call(
                _AGENT + "branch-configure",
                {
                    **scope,
                    "request_id": "configure",
                    "expected_head": snapshot["head_node_id"],
                    "configuration": {
                        **snapshot["configuration"],
                        "model_options": options,
                        **(
                            {
                                "tool_mode": "override",
                                "abilities": [_READ],
                                "bindings": [{"name": "branch_info", "ref": _READ}],
                            }
                            if managed
                            else {}
                        ),
                    },
                },
            )

            async def send(index, expected="completed"):
                receipt = await call(
                    "/api/project-room/messages",
                    {
                        **scope,
                        "text": f"U{index:02}",
                        "client_request_id": str(index),
                    },
                )
                await _wait_delivery(database, receipt["deliveries"][0]["delivery_id"], expected)

            for index in range(1, 6):
                await send(index)
            assert not summaries
            failed = scenario in ("small", "incomplete")
            await send(6, "failed" if failed else "completed")
            if managed or scenario == "manual":
                assert not summaries and len(dialogues) == 6
                if managed:
                    await send(7)
                else:
                    current = await call(_AGENT + "branch-configuration", scope)
                    await call(
                        _AGENT + "branch-compact",
                        {
                            **scope,
                            "request_id": "manual",
                            "expected_head": current["head_node_id"],
                        },
                    )
                    async with asyncio.timeout(5):
                        while True:
                            status = await call(_AGENT + "branch-compaction-status", scope)
                            if status["request"]["state"] == "done":
                                break
                            await asyncio.sleep(0.02)
                    await send(7)
            status = await call(_AGENT + "branch-compaction-status", scope)
            assert all(d["max_completion_tokens"] == 20000 for d in dialogues)
            if scenario != "small":
                (body,) = summaries
                assert body["model"] == "summarizer" and body["max_output_tokens"] == 6000
                assert "tools" not in body
                data = body["input"][-1]["content"]
                assert encoded_size(data) == 28001
                assert json.loads(data)["turns"] == [{"input": "U01", "reply": first}]
            else:
                assert not summaries
            if failed:
                assert len(dialogues) == 5 and status["summary"] is None
                assert status["automatic"]["reason"] == (
                    "SUMMARY_INPUT_TOO_LARGE" if scenario == "small" else "MODEL_INCOMPLETE"
                )
                return
            assert any(summary in m["content"] for m in dialogues[-1]["messages"])
            if managed:
                assert dialogues[-1]["tools"][0]["function"]["name"] == "branch_info"
                assert status["summary"] is None
            else:
                assert status["summary"]["model_endpoint"] == "summarizer"
                assert status["summary"]["endpoint_revision"]
    finally:
        await runner.cleanup()
