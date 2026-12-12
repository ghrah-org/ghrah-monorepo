import json
import os

import pytest
from aiohttp import web
from ghrah_subject.linux_sandbox import backend_available
from project_execution_fixture import model_edition
from test_project_execution import _create_agent, _edition, _wait_delivery, _wait_state
from test_project_managed_tools import _function, _reply

_AGENT = "project/project-agent-"
_WORKSPACE = "project/workspace-agent-"
_RESPOND = "/api/project-room/respond"
_REF = {"package": "ghrah.shell", "version": "0.1.0", "member": "execute_command"}


@pytest.mark.skipif(not backend_available(), reason="需要 Linux Bubblewrap")
async def test_room_shell_approval_restarts_runs_once_and_rechecks_workspace(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    subdir = workspace / "nested"
    subdir.mkdir()
    database = tmp_path / "core/core.sqlite3"
    results = []
    scenarios = {
        "deny": ("denied.txt", None),
        "approve": ("approved.txt", None),
        "changed": ("changed.txt", "nested"),
        "path-revoked": ("path-revoked.txt", None),
        "tool-revoked": ("tool-revoked.txt", None),
    }

    def arguments(key):
        name, cwd = scenarios[key]
        return {
            "command": f"printf '%s\\n' 'approved' >> {name} && printf '%s' 'done'",
            "working_dir": cwd,
        }

    async def infer(request):
        body = await request.json()
        messages = body["messages"]
        last = messages[-1]
        if last["role"] == "tool":
            call_id = last["tool_call_id"]
            assert messages[-2]["tool_calls"][0]["id"] == call_id
            results.append((call_id, json.loads(last["content"])))
            return _reply(text="原 Shell 调用已结算")
        if last["content"] == "other":
            return _reply(text="另一分支已运行")
        assert [item["function"]["name"] for item in body["tools"]] == ["execute_command"]
        key = last["content"]
        return _reply(calls=[_function(key, "execute_command", json.dumps(arguments(key)))])

    app = web.Application()
    app.router.add_post("/v1/chat/completions", infer)
    server = web.AppRunner(app, handler_cancellation=True)
    await server.setup()
    try:
        await web.TCPSite(server, "127.0.0.1", 0).start()
        manifest = model_edition(tmp_path, server.addresses[0][1])

        async def configure_paths(call, allow):
            current = await call(_WORKSPACE + "get", agent)
            roots = [str(workspace)] if allow else []
            await call(
                _WORKSPACE + "configure",
                {
                    **agent,
                    "expected_revision": current["revision"],
                    "override": current["override"],
                    "read_roots": roots,
                    "write_roots": roots,
                },
            )

        async def send(call, key, target=None):
            receipt = await call(
                "/api/project-room/messages",
                {
                    **agent,
                    "room_id": (target or room).room_id,
                    "client_request_id": key,
                    "text": key,
                },
            )
            return await _wait_delivery(database, receipt["deliveries"][0]["delivery_id"])

        async def read_turn(call, turn_id):
            transcript = await call(
                "/api/project-room/transcript",
                {"project_id": room.project_id, "room_id": room.room_id},
            )
            return next(turn for turn in transcript["turns"] if turn["turn_id"] == turn_id)

        async def wait_for_input(call, key):
            turn_id = await send(call, key)
            await _wait_state(database, turn_id, "paused")
            turn = await read_turn(call, turn_id)
            assert turn["error"] == "WAITING_HUMAN_INPUT"
            request = turn["human_input"]
            assert request == {
                "kind": "workspace_shell",
                "request_id": request["request_id"],
                "expires_at": request["expires_at"],
                "command": arguments(key)["command"],
                "cwd": str(subdir if key == "changed" else workspace),
                "read_roots": [str(workspace)],
                "write_roots": [str(workspace)],
                "timeout_ms": 300_000,
            }
            return turn, {
                **agent,
                "room_id": room.room_id,
                "request_id": request["request_id"],
                "kind": request["kind"],
            }

        async def finish(call, original, key, error=None):
            turn_id = original["turn_id"]
            await _wait_state(database, turn_id, "completed")
            turn = await read_turn(call, turn_id)
            assert turn["generation"] == original["generation"] + 1
            assert turn["reply"]["text"] == "原 Shell 调用已结算"
            assert "human_input" not in turn
            (value,) = [value for name, value in results if name == key]
            if error:
                assert value == {"error": error}
                assert turn["tool_calls"][0]["error"] == error
            return value

        async with _edition(manifest, {}) as call:
            agent, ((room, session), (other, _)) = await _create_agent(call, workspace)
            await configure_paths(call, True)
            await call(_AGENT + "start", agent)
            await call(_AGENT + "ability-grant", {**agent, "ref": _REF})
            await call(_AGENT + "ability-bind", {**agent, "ref": _REF, "name": "execute_command"})
            address = {**agent, "room_id": room.room_id, "branch_id": session.branch_id}
            (branch,) = (await call(_AGENT + "chain-branches", address))["items"]
            address["branch_id"] = branch["branch_id"]
            config = await call(_AGENT + "branch-configuration", address)
            await call(
                _AGENT + "branch-configure",
                {
                    **address,
                    "expected_head": config["head_node_id"],
                    "request_id": "shell",
                    "configuration": {
                        **config["configuration"],
                        "abilities": [_REF],
                        "tool_mode": "override",
                        "bindings": [{"name": "execute_command", "ref": _REF}],
                    },
                },
            )
            denied, reply = await wait_for_input(call, "deny")
            target = {
                **address,
                **{
                    key: denied[key]
                    for key in ("turn_id", "delivery_id", "instance_id", "generation")
                },
                "request_id": "manual-resume",
            }
            await call(_AGENT + "turn-resume", target, expected_error="WAITING_HUMAN_INPUT")
            await _wait_state(database, await send(call, "other", other), "completed")
            assert not (workspace / "denied.txt").exists()
            await call(
                _RESPOND,
                {**reply, "room_id": other.room_id, "answers": {"approve": True}},
                expected_error="NOT_FOUND",
            )
            await call(_RESPOND, {**reply, "answers": {"approve": False}})
            await finish(call, denied, "deny", "APPROVAL_DENIED")
            assert not (workspace / "denied.txt").exists()
            original, reply = await wait_for_input(call, "approve")
            await call(_AGENT + "stop", agent)

        async with _edition(manifest, {}) as call:
            restored = await read_turn(call, original["turn_id"])
            assert restored["human_input"] == original["human_input"]
            assert not (workspace / "approved.txt").exists()
            accepted = {**reply, "answers": {"approve": True}}
            await call(_RESPOND, accepted)
            await _wait_state(database, original["turn_id"], "resume_queued")
            assert not (workspace / "approved.txt").exists()

        async with _edition(manifest, {}) as call:
            await _wait_state(database, original["turn_id"], "resume_queued")
            await call(_AGENT + "start", agent)
            result = await finish(call, original, "approve")
            if result == {"error": "SANDBOX_START_FAILED"} and not os.environ.get(
                "GHRAH_REQUIRE_BUBBLEWRAP"
            ):
                pytest.skip("宿主禁止 Bubblewrap 创建命名空间")
            assert result["stdout"] == "done" and result["exit_code"] == 0, result
            receipt = result["receipt"]
            assert receipt["started"] and receipt["backend"] == "bubblewrap"
            assert receipt["actual"]["network"] == "disabled"
            assert receipt["actual"]["write_roots"] == [str(workspace)]
            completed = workspace / "approved.txt"
            assert completed.read_bytes() == b"approved\n"
            await call(_RESPOND, accepted)
            await call(
                _RESPOND,
                {**accepted, "answers": {"approve": False}},
                expected_error="IDEMPOTENCY_CONFLICT",
            )
            assert completed.read_bytes() == b"approved\n"

            for key, error in (
                ("changed", "WORKSPACE_PLAN_CHANGED"),
                ("path-revoked", "ACCESS_DENIED"),
                ("tool-revoked", "ABILITY_DENIED"),
            ):
                pending, reply = await wait_for_input(call, key)
                await call(_AGENT + "stop", agent)
                await call(_RESPOND, {**reply, "answers": {"approve": True}})
                if key == "changed":
                    subdir.rename(workspace / "old-nested")
                    subdir.mkdir()
                elif key == "path-revoked":
                    await configure_paths(call, False)
                else:
                    await call(_AGENT + "ability-revoke", {**agent, "ref": _REF})
                await call(_AGENT + "start", agent)
                await finish(call, pending, key, error)
                name, cwd = scenarios[key]
                assert not ((workspace / (cwd or ".")) / name).exists()
                if key == "path-revoked":
                    await configure_paths(call, True)
            assert not (workspace / "old-nested/changed.txt").exists()
    finally:
        await server.cleanup()
