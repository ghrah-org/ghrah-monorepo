import asyncio
import json
import sqlite3
from contextlib import closing

import pytest
from agentconf import AgentsConfig
from agentconf.models.capability_profile import CapabilityProfile
from aiohttp import web
from project_execution_fixture import model_edition
from test_project_execution import _create_agent, _edition, _wait_delivery, _wait_state

_AGENT = "project/project-agent-"
_READ = {"package": "ghrah.core", "version": "0.1.0", "member": "branch_info"}
_TOOL_IDS = ["first", "second"]
_TRIGGER = "查看会话"
_SUMMARY = "旧对话的已确认决策"


@pytest.mark.parametrize("pause_before_compaction", [False, True], ids=["adopted", "pending"])
@pytest.mark.parametrize("endpoint_budget", [False, True], ids=["ipc", "tokens"])
async def test_managed_tool_compaction_keeps_pairs_and_history_after_restart(
    tmp_path, endpoint_budget, pause_before_compaction
):
    initial = [f"旧消息{index}：" + "文" * (450 if endpoint_budget else 1000) for index in range(7)]
    pause_point = asyncio.Event()
    cancelled = asyncio.Event()
    summaries = []
    continued = []

    async def wait_for_pause():
        pause_point.set()
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()

    async def infer(request):
        body = await request.json()
        if body["model"] == "structured-budget":
            assert body["max_completion_tokens"] == 512
        messages = body["messages"]
        if messages[0]["content"].startswith("压缩以下已完成的对话"):
            assert "tools" not in body
            summaries.append(json.loads(messages[-1]["content"]))
            message = {"content": _SUMMARY}
        elif messages[-1]["role"] == "tool":
            continued.append(body)
            assert [m["tool_call_id"] for m in messages[-2:]] == _TOOL_IDS
            assert [item["id"] for item in messages[-3]["tool_calls"]] == _TOOL_IDS
            assert all(json.loads(m["content"])["agent"]["branch_id"] for m in messages[-2:])
            assert [definition["function"]["name"] for definition in body["tools"]] == [
                "branch_info"
            ]
            assert messages[-4]["content"] == _TRIGGER
            assert messages[1]["content"] == f"此前对话摘要：\n{_SUMMARY}"
            assert not any(m.get("content") == initial[0] for m in messages)
            assert all(any(m.get("content") == text for m in messages) for text in initial[-4:])
            if not pause_before_compaction and not pause_point.is_set():
                await wait_for_pause()
            message = {"content": "已读取"}
        elif messages[-1]["content"] == _TRIGGER:
            assert summaries == [] and messages[1]["content"] == initial[0]
            if pause_before_compaction and not pause_point.is_set():
                await wait_for_pause()
            message = {
                "content": "查询中" * (350 if endpoint_budget else 700),
                "tool_calls": [
                    {
                        "id": key,
                        "type": "function",
                        "function": {"name": "branch_info", "arguments": "{}"},
                    }
                    for key in _TOOL_IDS
                ],
            }
        else:
            message = {"content": "答" * (520 if endpoint_budget else 1160)}
        return web.json_response({"choices": [{"message": message}]})

    app = web.Application()
    app.router.add_post("/v1/chat/completions", infer)
    runner = web.AppRunner(app, handler_cancellation=True)
    await runner.setup()
    try:
        await web.TCPSite(runner, "127.0.0.1", 0).start()
        manifest = model_edition(tmp_path, runner.addresses[0][1], mapping_grant=endpoint_budget)
        if endpoint_budget:
            with AgentsConfig(tmp_path / "agentconf.db") as config:
                profile = config.catalog_create(
                    CapabilityProfile(
                        model_key="local/structured-budget",
                        display_name="工具窗口",
                        max_context_length=27_000,
                        max_output_length=512,
                    )
                )
                config.create_model_endpoint(
                    "test-provider",
                    "structured-budget",
                    "structured-budget",
                    "openai.chat_completions",
                    capabilities_key=profile.model_key,
                )
        workspace = tmp_path / "workspace"
        workspace.mkdir()
        database = tmp_path / "core/core.sqlite3"
        async with _edition(manifest, {}) as call:
            agent, ((room, session), _) = await _create_agent(call, workspace)
            branch_scope = {**agent, "room_id": room.room_id, "branch_id": session.branch_id}
            (branch,) = (await call(_AGENT + "chain-branches", branch_scope))["items"]
            branch_scope["branch_id"] = branch["branch_id"]

            async def send(key, text):
                result = await call(
                    "/api/project-room/messages",
                    {
                        **agent,
                        "room_id": room.room_id,
                        "client_request_id": key,
                        "text": text,
                    },
                )
                return await _wait_delivery(database, result["deliveries"][0]["delivery_id"])

            await call(_AGENT + "start", agent)
            for index, text in enumerate(initial):
                turn = await send(f"input-{index}", text)
                await _wait_state(database, turn, "completed")
            await call(_AGENT + "ability-grant", {**agent, "ref": _READ})
            await call(_AGENT + "ability-bind", {**agent, "ref": _READ, "name": "branch_info"})
            baseline = await call(_AGENT + "branch-configuration", branch_scope)
            await call(
                _AGENT + "branch-configure",
                {
                    **branch_scope,
                    "expected_head": baseline["head_node_id"],
                    "request_id": "tool-branch",
                    "configuration": {
                        **baseline["configuration"],
                        **({"model_endpoint": "structured-budget"} if endpoint_budget else {}),
                        "abilities": [_READ],
                        "tool_mode": "override",
                        "bindings": [{"name": "branch_info", "ref": _READ}],
                    },
                },
            )
            turn_id = await send("tool-run", _TRIGGER)
            await asyncio.wait_for(pause_point.wait(), 5)
            transcript = await call(
                "/api/project-room/transcript",
                {
                    "project_id": room.project_id,
                    "room_id": room.room_id,
                },
            )
            turn = next(item for item in transcript["turns"] if item["turn_id"] == turn_id)
            target = {
                **branch_scope,
                **{
                    key: turn[key]
                    for key in ("turn_id", "delivery_id", "generation", "instance_id")
                },
            }
            await call(_AGENT + "turn-pause", {**target, "mode": "hard", "request_id": "pause"})
            await asyncio.wait_for(cancelled.wait(), 5)
            await _wait_state(database, turn_id, "paused")

        async with _edition(manifest, {}) as call:
            if (await call(_AGENT + "get", agent))["runtime"]["phase"] == "disabled":
                await call(_AGENT + "start", agent)
            await call(_AGENT + "turn-resume", {**target, "request_id": "continue"})
            await _wait_state(database, turn_id, "completed")
            branch = await call(_AGENT + "branch-compaction-status", branch_scope)
            assert branch["automatic"] == {"turn_id": turn_id, "state": "compacted", "reason": None}
            assert branch["usage"]["compaction"]["calls"] == 1
            if endpoint_budget:
                assert branch["budget"]["model_endpoint"] == "structured-budget"
        assert len(summaries) == 1 and summaries[0]["turns"][0]["input"] == initial[0]
        if pause_before_compaction:
            assert len(continued) == 1
        else:
            assert len(continued) == 2 and continued[0] == continued[1]
        with closing(sqlite3.connect(database)) as db:
            assert db.execute(
                """
                SELECT call_id, state, execution_generation
                FROM managed_tool_calls WHERE turn_id = ? ORDER BY position
            """,
                (turn_id,),
            ).fetchall() == [
                (key, "returned", 2 if pause_before_compaction else 1) for key in _TOOL_IDS
            ]
            selections = db.execute(
                """SELECT s.replacements FROM model_history_selections s
                   JOIN agent_events e ON e.event_id=s.request_event_id
                   WHERE e.turn_id=? AND e.kind='model_requested'""",
                (turn_id,),
            ).fetchall()
            assert len(selections) == len(continued)
            assert len({row[0] for row in selections}) == 1
            assert db.execute("SELECT COUNT(*) FROM branch_summary_versions").fetchone() == (0,)
            assert db.execute(
                """
                SELECT COUNT(*) FROM model_usage WHERE turn_id = ? AND purpose = 'compaction'
            """,
                (turn_id,),
            ).fetchone() == (1,)
    finally:
        await runner.cleanup()
