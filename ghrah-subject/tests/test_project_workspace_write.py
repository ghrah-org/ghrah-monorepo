import json
import sqlite3
from contextlib import closing
from dataclasses import asdict

import pytest
from aiohttp import web
from ghrah.ability.system_entries import EXECUTE_TOOL
from ghrah.persistence.action_chain_schema import upgrade_controlled_action_chain
from ghrah.persistence.schema import SCHEMA_VERSION
from project_execution_fixture import model_edition
from test_project_execution import _create_agent, _edition, _wait_state
from test_project_managed_tools import _function, _reply

_AGENT = "project/project-agent-"
_WORKSPACE = "project/workspace-agent-"
_RESPOND = "/api/project-room/respond"
_REF = {"package": "ghrah.fs", "version": "0.1.0", "member": "write_file"}


@pytest.mark.parametrize(
    "version", [18, 20, None], ids=["v18-direct", "v20-direct", "managed-dispatch"]
)
async def test_room_workspace_write_approval_upgrades_restarts_and_revalidates(tmp_path, version):
    forwarded = version is None
    model_name = EXECUTE_TOOL.member if forwarded else _REF["member"]
    tool_wire = {"name": model_name, **({"target_ref": _REF} if forwarded else {})}
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    database = tmp_path / "core/core.sqlite3"
    changed_file = workspace / "changed.txt"
    changed_file.write_text("原内容", encoding="utf-8")
    observed = []
    content = "批准后的实际内容\n"
    files = {
        "拒绝": "denied/new.txt",
        "批准": "approved/new.txt",
        "重启后答复": "after-restart.txt",
        "变更": "changed.txt",
        "撤销路径": "path-revoked.txt",
        "撤销工具": "tool-revoked.txt",
        "越权": "../outside.txt",
    }
    ids = {prompt: f"write-{position}" for position, prompt in enumerate(files)}
    prompts = {call_id: prompt for prompt, call_id in ids.items()}

    async def infer(request):
        body = await request.json()
        messages = body["messages"]
        last = messages[-1]
        if last["role"] == "tool":
            call_id = last["tool_call_id"]
            assert messages[-2]["tool_calls"][0]["id"] == call_id
            observed.append((prompts[call_id], json.loads(last["content"])))
            return _reply(text="原调用已结算")
        prompt = last["content"]
        if prompt == "独立轮次":
            return _reply(text="执行槽已释放")
        assert [tool["function"]["name"] for tool in body["tools"]] == [model_name]
        arguments = {"file_path": files[prompt], "content": content}
        if forwarded:
            arguments = {"ref": _REF, "arguments": arguments}
        return _reply(calls=[_function(ids[prompt], model_name, json.dumps(arguments))])

    app = web.Application()
    app.router.add_post("/v1/chat/completions", infer)
    server = web.AppRunner(app, handler_cancellation=True)
    await server.setup()
    try:
        await web.TCPSite(server, "127.0.0.1", 0).start()
        manifest = model_edition(tmp_path, server.addresses[0][1])

        async def configure_paths(call, *, write):
            current = await call(_WORKSPACE + "get", agent)
            await call(
                _WORKSPACE + "configure",
                {
                    **agent,
                    "expected_revision": current["revision"],
                    "override": current["override"],
                    "read_roots": [str(workspace)],
                    "write_roots": [str(workspace)] if write else [],
                },
            )

        async def send(call, prompt, target=None):
            receipt = await call(
                "/api/project-room/messages",
                {
                    **agent,
                    "room_id": (target or room).room_id,
                    "client_request_id": ids.get(prompt, "independent"),
                    "text": prompt,
                },
            )
            return receipt["deliveries"][0]["turn_id"]

        async def read_turn(call, turn_id, target=None):
            transcript = await call(
                "/api/project-room/transcript",
                {"project_id": room.project_id, "room_id": (target or room).room_id},
            )
            return next(turn for turn in transcript["turns"] if turn["turn_id"] == turn_id)

        async def wait_for_approval(call, prompt, target=None):
            turn_id = await send(call, prompt, target)
            await _wait_state(database, turn_id, "paused")
            turn = await read_turn(call, turn_id, target)
            assert turn["error"] == "WAITING_HUMAN_INPUT"
            assert turn["tool_calls"] == [
                {"call_id": ids[prompt], **tool_wire, "state": "queued", "error": None}
            ]
            request = turn["human_input"]
            assert request == {
                "kind": "workspace_write",
                "request_id": request["request_id"],
                "expires_at": request["expires_at"],
                "file_path": str(workspace / files[prompt]),
                "bytes": len(content.encode()),
                "overwrite": prompt == "变更",
                "preview": content,
                "truncated": False,
            }
            return turn, {
                **agent,
                "room_id": (target or room).room_id,
                "kind": request["kind"],
                "request_id": request["request_id"],
            }

        async def finish(call, original, prompt, result, target=None):
            turn_id = original["turn_id"]
            await _wait_state(database, turn_id, "completed")
            turn = await read_turn(call, turn_id, target)
            assert turn["reply"]["text"] == "原调用已结算"
            assert turn["generation"] == original["generation"] + 1
            assert "human_input" not in turn
            assert turn["tool_calls"] == [
                {
                    "call_id": ids[prompt],
                    **tool_wire,
                    "state": "failed" if "error" in result else "completed",
                    "error": result.get("error"),
                }
            ]
            assert [value for call_id, value in observed if call_id == prompt] == [result]

        async def select_write_tool(call, session_id):
            scope = {**agent, "session_id": session_id}
            (branch,) = (await call(_AGENT + "chain-branches", scope))["items"]
            scope["branch_id"] = branch["branch_id"]
            baseline = await call(_AGENT + "branch-configuration", scope)
            await call(
                _AGENT + "branch-configure",
                {
                    **scope,
                    "request_id": f"select-{session_id}",
                    "expected_head": baseline["head_node_id"],
                    "configuration": {
                        **baseline["configuration"],
                        "abilities": [_REF],
                        "tool_mode": "override",
                        "bindings": [] if forwarded else [{"name": "write_file", "ref": _REF}],
                    },
                },
            )

        async with _edition(manifest, {}) as call:
            agent, ((room, session), (other, other_session)) = await _create_agent(call, workspace)
            await configure_paths(call, write=True)
            await call(_AGENT + "start", agent)
            await call(_AGENT + "ability-grant", {**agent, "ref": _REF})
            if forwarded:
                await call(_AGENT + "ability-grant", {**agent, "ref": asdict(EXECUTE_TOOL)})
            else:
                await call(_AGENT + "ability-bind", {**agent, "ref": _REF, "name": "write_file"})
            await select_write_tool(call, session.session_id)
            denied, response = await wait_for_approval(call, "拒绝")
            assert not (workspace / "denied").exists()
            await _wait_state(database, await send(call, "独立轮次", other), "completed")
            await call(
                _RESPOND,
                {**response, "room_id": other.room_id, "answers": {"approve": True}},
                expected_error="NOT_FOUND",
            )
            await call(
                _RESPOND, {**response, "kind": "ask", "answers": None}, expected_error="NOT_FOUND"
            )
            await call(
                _RESPOND,
                {**response, "answers": {"approve": "yes"}},
                expected_error="INVALID_ARGUMENT",
            )
            await call(_RESPOND, {**response, "answers": {"approve": False}})
            await finish(call, denied, "拒绝", {"error": "APPROVAL_DENIED"})
            assert not (workspace / "denied").exists()

            await select_write_tool(call, other_session.session_id)
            waiting, waiting_response = await wait_for_approval(call, "重启后答复", other)
            original, response = await wait_for_approval(call, "批准")
            await call(_AGENT + "stop", agent)
            approval = {**response, "answers": {"approve": True}}
            await call(_RESPOND, approval)
            await _wait_state(database, original["turn_id"], "resume_queued")
            assert not (workspace / "approved").exists()

        with closing(sqlite3.connect(database)) as db, db:
            # v18 工具工作树尚无并发、分支压缩和 RoomLog 表。
            if version == 18:
                for table in (
                    "room_history_archives",
                    "agent_execution_policies",
                    "branch_compaction_requests",
                    "branch_summary_versions",
                    "branch_context_observations",
                ):
                    db.execute(f"DROP TABLE {table}")
                db.execute("DROP INDEX model_usage_by_branch")
                db.execute("ALTER TABLE model_usage DROP COLUMN branch_id")
                db.execute("DROP TRIGGER action_chain_check_turn")
                db.execute("DROP TRIGGER action_chain_settle_turn")
                upgrade_controlled_action_chain(db)
            elif version == 20:
                # v20 的旧继续入口可预约未答的轮次，批准记录仍处于待答状态。
                db.execute(
                    "UPDATE deliveries SET state = 'resume_queued', error = NULL "
                    "WHERE delivery_id = ?",
                    (waiting["delivery_id"],),
                )
            if version is not None:
                db.execute("ALTER TABLE managed_tool_calls DROP COLUMN target_ref")
                db.execute(f"PRAGMA user_version = {version}")
            assert db.execute("PRAGMA foreign_key_check").fetchall() == []

        async with _edition(manifest, {}) as call:
            with closing(sqlite3.connect(database)) as db:
                assert db.execute("PRAGMA user_version").fetchone() == (SCHEMA_VERSION,)
                assert db.execute("PRAGMA foreign_key_check").fetchall() == []
            restored = await read_turn(call, waiting["turn_id"], other)
            assert restored["human_input"] == waiting["human_input"]
            assert restored["tool_calls"] == waiting["tool_calls"]
            await call(
                _AGENT + "turn-resume",
                {
                    **agent,
                    **{
                        key: restored[key]
                        for key in (
                            "session_id",
                            "branch_id",
                            "delivery_id",
                            "turn_id",
                            "generation",
                            "instance_id",
                        )
                    },
                    "request_id": "manual-resume",
                },
                expected_error="WAITING_HUMAN_INPUT",
            )
            assert not (workspace / files["重启后答复"]).exists()
            await _wait_state(database, original["turn_id"], "resume_queued")
            await call(_AGENT + "start", agent)
            written = workspace / files["批准"]
            await finish(
                call,
                original,
                "批准",
                {"file_path": str(written), "bytes_written": len(content.encode())},
            )
            assert written.read_bytes() == content.encode()
            await call(_RESPOND, {**waiting_response, "answers": {"approve": True}})
            after_restart = workspace / files["重启后答复"]
            await finish(
                call,
                waiting,
                "重启后答复",
                {"file_path": str(after_restart), "bytes_written": len(content.encode())},
                other,
            )
            assert after_restart.read_bytes() == content.encode()
            before = written.stat()
            await call(_RESPOND, approval)
            await call(
                _RESPOND,
                {**approval, "answers": {"approve": False}},
                expected_error="IDEMPOTENCY_CONFLICT",
            )
            assert written.stat() == before

            outside = await send(call, "越权")
            await _wait_state(database, outside, "completed")
            assert "human_input" not in await read_turn(call, outside)
            assert observed[-1] == ("越权", {"error": "ACCESS_DENIED"})
            assert not (tmp_path / "outside.txt").exists()

            for prompt, error in (
                ("变更", "WORKSPACE_PLAN_CHANGED"),
                ("撤销路径", "ACCESS_DENIED"),
                ("撤销工具", "ABILITY_DENIED"),
            ):
                pending, response = await wait_for_approval(call, prompt)
                await call(_AGENT + "stop", agent)
                await call(_RESPOND, {**response, "answers": {"approve": True}})
                if prompt == "变更":
                    assert changed_file.read_text(encoding="utf-8") == "原内容"
                    changed_file.write_text("批准后的外部变更", encoding="utf-8")
                elif prompt == "撤销路径":
                    await configure_paths(call, write=False)
                else:
                    await call(_AGENT + "ability-revoke", {**agent, "ref": _REF})
                await call(_AGENT + "start", agent)
                await finish(call, pending, prompt, {"error": error})
                if prompt == "撤销路径":
                    assert not (workspace / files[prompt]).exists()
                    await configure_paths(call, write=True)
                if prompt == "撤销工具":
                    assert not (workspace / files[prompt]).exists()
            assert changed_file.read_text(encoding="utf-8") == "批准后的外部变更"
    finally:
        await server.cleanup()
