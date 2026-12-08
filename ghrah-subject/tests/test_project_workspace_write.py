import json

from aiohttp import web
from project_execution_fixture import model_edition
from test_project_execution import _create_agent, _edition, _wait_state
from test_project_managed_tools import _function, _reply

_AGENT = "project/project-agent-"
_WORKSPACE = "project/workspace-agent-"
_RESPOND = "/api/project-room/respond"
_REF = {"package": "ghrah.fs", "version": "0.1.0", "member": "write_file"}


async def test_room_workspace_write_approval_restarts_and_revalidates(tmp_path):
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
        assert [tool["function"]["name"] for tool in body["tools"]] == ["write_file"]
        arguments = {"file_path": files[prompt], "content": content}
        return _reply(calls=[_function(ids[prompt], "write_file", json.dumps(arguments))])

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

        async def read_turn(call, turn_id):
            transcript = await call(
                "/api/project-room/transcript",
                {"project_id": room.project_id, "room_id": room.room_id},
            )
            return next(turn for turn in transcript["turns"] if turn["turn_id"] == turn_id)

        async def wait_for_approval(call, prompt):
            turn_id = await send(call, prompt)
            await _wait_state(database, turn_id, "paused")
            turn = await read_turn(call, turn_id)
            assert turn["error"] == "WAITING_HUMAN_INPUT"
            assert turn["tool_calls"] == [
                {"call_id": ids[prompt], "name": "write_file", "state": "queued", "error": None}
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
                "room_id": room.room_id,
                "kind": request["kind"],
                "request_id": request["request_id"],
            }

        async def finish(call, original, prompt, result):
            turn_id = original["turn_id"]
            await _wait_state(database, turn_id, "completed")
            turn = await read_turn(call, turn_id)
            assert turn["reply"]["text"] == "原调用已结算"
            assert turn["generation"] == original["generation"] + 1
            assert "human_input" not in turn
            assert turn["tool_calls"] == [
                {
                    "call_id": ids[prompt],
                    "name": "write_file",
                    "state": "failed" if "error" in result else "completed",
                    "error": result.get("error"),
                }
            ]
            assert [value for call_id, value in observed if call_id == prompt] == [result]

        async with _edition(manifest, {}) as call:
            agent, ((room, session), (other, _)) = await _create_agent(call, workspace)
            await configure_paths(call, write=True)
            await call(_AGENT + "start", agent)
            await call(_AGENT + "ability-grant", {**agent, "ref": _REF})
            await call(_AGENT + "ability-bind", {**agent, "ref": _REF, "name": "write_file"})
            scope = {**agent, "session_id": session.session_id}
            (branch,) = (await call(_AGENT + "chain-branches", scope))["items"]
            scope["branch_id"] = branch["branch_id"]
            baseline = await call(_AGENT + "branch-configuration", scope)
            await call(
                _AGENT + "branch-configure",
                {
                    **scope,
                    "request_id": "select",
                    "expected_head": baseline["head_node_id"],
                    "configuration": {
                        **baseline["configuration"],
                        "abilities": [_REF],
                        "bindings": [{"name": "write_file", "ref": _REF}],
                    },
                },
            )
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

            original, response = await wait_for_approval(call, "批准")
            await call(_AGENT + "stop", agent)
            approval = {**response, "answers": {"approve": True}}
            await call(_RESPOND, approval)
            await _wait_state(database, original["turn_id"], "resume_queued")
            assert not (workspace / "approved").exists()

        async with _edition(manifest, {}) as call:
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
