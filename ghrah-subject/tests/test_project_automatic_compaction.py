import json
import sys

import pytest
from agentconf import AgentsConfig
from agentconf.models.capability_profile import CapabilityProfile
from aiohttp import web
from ghrah_kernel.mapping import MAX_MAPPING_BYTES
from project_execution_fixture import model_edition
from test_project_execution import _create_agent, _edition, _wait_state

_AGENT = "project/project-agent-"
_SUMMARY = "自动摘要保留早期决策"
_PREFIX = "此前对话摘要："
_TRIGGER = "触发" + "文" * 1000


@pytest.mark.parametrize("mode", ["success", "soft-failure", "hard-failure", "token-window"])
async def test_automatic_plain_text_compaction_rechecks_the_real_input_budget(tmp_path, mode):
    dialog = {}
    summaries = []
    token_window = mode == "token-window"
    success = mode in ("success", "token-window")
    initial = [f"记录{index}：" + "文" * (350 if token_window else 1000) for index in range(7)]
    output_limits = {}

    async def infer(request):
        body = await request.json()
        messages = body["messages"]
        if messages[0]["content"].startswith("压缩以下已完成的对话"):
            summaries.append(json.loads(messages[-1]["content"]))
            if not success:
                return web.json_response({"error": {"message": "摘要端点暂不可用"}}, status=500)
            text = _SUMMARY
        else:
            contents = [item["content"] for item in messages]
            dialog[contents[-1]] = contents
            output_limits[contents[-1]] = body.get("max_completion_tokens")
            text = "答" * (360 if token_window else 1250) if contents[-1] in initial else "收到"
        return web.json_response(
            {
                "choices": [{"message": {"content": text}}],
                "usage": {"prompt_tokens": 34, "completion_tokens": 12},
            }
        )

    app = web.Application()
    app.router.add_post("/v1/chat/completions", infer)
    runner = web.AppRunner(app, handler_cancellation=True)
    await runner.setup()
    try:
        await web.TCPSite(runner, "127.0.0.1", 0).start()
        manifest = model_edition(tmp_path, runner.addresses[0][1], mapping_grant=token_window)
        if token_window:
            with AgentsConfig(tmp_path / "agentconf.db") as config:
                profile = config.catalog_create(
                    CapabilityProfile(
                        model_key="local/auto-window",
                        display_name="窗口压缩",
                        max_context_length=18_000,
                        max_output_length=1000,
                    )
                )
                config.create_model_endpoint(
                    "test-provider",
                    "budget-auto",
                    "fixture-window",
                    "openai.chat_completions",
                    capabilities_key=profile.model_key,
                )
        workspace = tmp_path / "workspace"
        workspace.mkdir()
        database = tmp_path / "core/core.sqlite3"
        async with _edition(manifest, {}) as call:
            agent, ((room, session), _) = await _create_agent(call, workspace)
            scope = {**agent, "room_id": room.room_id, "branch_id": session.branch_id}

            async def send(text, key, branch_id, *, expected="completed"):
                receipt = await call(
                    "/api/project-room/messages",
                    {
                        **agent,
                        "room_id": room.room_id,
                        "client_request_id": key,
                        "text": text,
                        "branch_id": branch_id,
                    },
                )
                (delivery,) = receipt["deliveries"]
                await _wait_state(database, delivery["turn_id"], expected)
                return delivery["turn_id"]

            async def main_branch():
                (branch,) = (await call(_AGENT + "chain-branches", scope))["items"]
                return branch

            async def summary_status(branch_id):
                return await call(
                    _AGENT + "branch-compaction-status", {**scope, "branch_id": branch_id}
                )

            await call(_AGENT + "start", agent)
            branch_id = (await main_branch())["branch_id"]
            for index, text in enumerate(initial):
                await send(text, f"history-{index}", branch_id)
            assert len(dialog) == 7 and summaries == []
            main = await main_branch()
            if mode == "hard-failure" or token_window:
                target = {**scope, "branch_id": branch_id}
                current = await call(_AGENT + "branch-configuration", target)
                await call(
                    _AGENT + "branch-configure",
                    {
                        **target,
                        "expected_head": current["head_node_id"],
                        "request_id": "large-system-prompt",
                        "configuration": {
                            **current["configuration"],
                            **(
                                {"model_endpoint": "budget-auto"}
                                if token_window
                                else {"system_prompt": "约" * 4000}
                            ),
                        },
                    },
                )
                main = await main_branch()
            earlier = None
            if success:
                earlier = await call(
                    _AGENT + "chain-fork",
                    {
                        **scope,
                        "branch_id": branch_id,
                        "node_id": main["head_node_id"],
                        "name": "压缩前派生",
                        "request_id": "fork-before-auto",
                    },
                )
            turn = await send(
                _TRIGGER,
                "auto",
                branch_id,
                expected="failed" if mode == "hard-failure" else "completed",
            )
            assert len(summaries) == 1
            assert "记录0" in json.dumps(summaries[0], ensure_ascii=False)
            status = await summary_status(branch_id)
            assert status["automatic"] == {
                "turn_id": turn,
                "state": "compacted" if success else "failed",
                "reason": None if success else "MODEL_REQUEST_FAILED",
            }
            budget = status["budget"]
            expected_limit = (
                MAX_MAPPING_BYTES if token_window and sys.platform == "linux" else 56 * 1024
            )
            assert budget["ipc_limit_bytes"] == expected_limit
            assert budget["encoded_bytes"] > 0
            assert status["usage"]["dialogue"]["input_tokens"] == 34 * (
                7 if mode == "hard-failure" else 8
            )
            if success:
                assert status["usage"]["compaction"]["input_tokens"] == 34
            else:
                assert "compaction" not in status["usage"]
            if mode == "hard-failure":
                transcript = await call(
                    "/api/project-room/transcript",
                    {"project_id": room.project_id, "room_id": room.room_id},
                )
                failed = next(item for item in transcript["turns"] if item["turn_id"] == turn)
                assert failed["error"] == "MODEL_INPUT_TOO_LARGE"
                assert _TRIGGER not in dialog and status["summary"] is None
            elif mode == "soft-failure":
                assert initial[0] in dialog[_TRIGGER] and status["summary"] is None
            else:
                assert earlier is not None
                if token_window:
                    assert output_limits[_TRIGGER] == 1000
                    assert budget["context_window_tokens"] == 18_000
                    assert budget["reserved_output_tokens"] == 1000
                    assert budget["estimated_input_tokens"] < 17_000
                    assert budget["model_endpoint"] == "budget-auto"
                assert dialog[_TRIGGER][1] == f"{_PREFIX}\n{_SUMMARY}"
                assert initial[0] not in dialog[_TRIGGER]
                assert all(text in dialog[_TRIGGER] for text in initial[-4:])
                assert (await summary_status(earlier["branch_id"]))["summary"] is None
                later = await call(
                    _AGENT + "chain-fork",
                    {
                        **scope,
                        "branch_id": branch_id,
                        "node_id": status["summary"]["node_id"],
                        "name": "压缩后派生",
                        "request_id": "fork-after-auto",
                    },
                )
                fork_status = await summary_status(later["branch_id"])
                assert fork_status["summary"] == status["summary"]
                assert fork_status["budget"] is None and fork_status["automatic"] is None
                assert fork_status["usage"] == {}
                await send("确认派生输入", "check-fork", later["branch_id"])
                assert dialog["确认派生输入"][1] == f"{_PREFIX}\n{_SUMMARY}"
                assert (await summary_status(later["branch_id"]))["usage"]["dialogue"]["calls"] == 1
    finally:
        await runner.cleanup()
