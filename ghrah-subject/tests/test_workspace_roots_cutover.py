import hashlib
import json
import sqlite3
from contextlib import closing
from pathlib import Path

from aiohttp import web
from project_execution_fixture import model_edition
from test_project_execution import _create_agent, _edition, _wait_delivery, _wait_state
from test_project_managed_tools import _function, _reply

_AGENT = "project/project-agent-"
_WORKSPACE = "project/workspace-"
_RESPOND = "/api/project-room/respond"
_CONTENT = "经当前路径策略批准\n"


def _legacy_plan_id(work: Path, revision: int) -> str:
    # 旧计划使用同一 cwd、写根和不存在的目标，且没有路径策略版本。
    info = work.stat()
    value = _CONTENT.encode()
    fingerprint = (
        {"file_path": str(work / "result.txt"), "bytes": len(value), "overwrite": False},
        str(work),
        str(work),
        revision,
        (str(work),),
        hashlib.sha256(value).hexdigest(),
        True,
        [(info.st_dev, info.st_ino)],
        (),
        None,
    )
    return hashlib.sha256(json.dumps(fingerprint, sort_keys=True).encode()).hexdigest()


async def test_workspace_roots_retirement_preserves_grants_but_rejects_old_approval(tmp_path):
    parent = tmp_path / "external"
    work, neighbor = parent / "work", parent / "neighbor"
    revoked, other_cwd, protected = (
        tmp_path / key for key in ("revoked", "other-cwd", "data-private")
    )
    for folder in (work, neighbor, revoked, other_cwd, protected):
        folder.mkdir(parents=True)
    (work / "note.txt").write_text("旧挂载的内容", encoding="utf-8")
    (revoked / "note.txt").write_text("已撤权", encoding="utf-8")
    (neighbor / "note.txt").write_text("父目录里的其他文件", encoding="utf-8")
    database = tmp_path / "core/core.sqlite3"
    result = work / "result.txt"
    calls = {
        "old-write": ("write_file", {"file_path": "result.txt", "content": _CONTENT}),
        "fresh-write": ("write_file", {"file_path": "result.txt", "content": _CONTENT}),
        "read": ("read_file", {"file_path": "note.txt"}),
        "revoked-read": ("read_file", {"file_path": str(revoked / "note.txt")}),
        "revoked-write": (
            "write_file",
            {"file_path": str(revoked / "result.txt"), "content": "禁止"},
        ),
        "neighbor-read": ("read_file", {"file_path": str(neighbor / "note.txt")}),
    }
    returned = []

    async def model(request):
        messages = (await request.json())["messages"]
        last = messages[-1]
        if last["role"] == "tool":
            call_id = last["tool_call_id"]
            assert messages[-2]["tool_calls"][0]["id"] == call_id
            returned.append((call_id, json.loads(last["content"])))
            return _reply(text="原调用已结算")
        call_id = last["content"]
        name, arguments = calls[call_id]
        return _reply(calls=[_function(call_id, name, json.dumps(arguments))])

    app = web.Application()
    app.router.add_post("/v1/chat/completions", model)
    server = web.AppRunner(app, handler_cancellation=True)
    await server.setup()
    try:
        await web.TCPSite(server, "127.0.0.1", 0).start()
        manifest = model_edition(tmp_path, server.addresses[0][1])
        source = manifest.read_text().replace(
            'workspace_protected_roots = [".ghrah-data", ".agentconf", "~/.agentconf"]',
            f"workspace_protected_roots = {json.dumps([str(protected)])}",
        )
        legacy_setting = 'workspace_roots = ["."]\n'
        legacy_manifest = source.replace(
            "[settings.subject]\n", f"[settings.subject]\n{legacy_setting}"
        )
        manifest.write_text(legacy_manifest)

        async def send(call, call_id):
            receipt = await call(
                "/api/project-room/messages",
                {**agent, "room_id": room.room_id, "client_request_id": call_id, "text": call_id},
            )
            return await _wait_delivery(database, receipt["deliveries"][0]["delivery_id"])

        async def approval(call, turn_id):
            await _wait_state(database, turn_id, "paused")
            transcript = await call(
                "/api/project-room/transcript", {**project, "room_id": room.room_id}
            )
            turn = next(row for row in transcript["turns"] if row["turn_id"] == turn_id)
            assert turn["error"] == "WAITING_HUMAN_INPUT"
            assert turn["human_input"]["file_path"] == str(result)
            return {
                **agent,
                "room_id": room.room_id,
                "kind": "workspace_write",
                "request_id": turn["human_input"]["request_id"],
                "answers": {"approve": True},
            }

        async with _edition(manifest, {}, cwd=tmp_path) as call:
            agent, ((room, session), _) = await _create_agent(call, work)
            project = {"project_id": agent["project_id"]}
            baseline_mounts = await call(_WORKSPACE + "list", project)
            await call(
                _WORKSPACE + "attach",
                {
                    **project,
                    "expected_revision": baseline_mounts["revision"],
                    "request_id": "revoked-mount",
                    "name": "将撤权的目录",
                    "path": str(revoked),
                },
            )
            initial = await call(_WORKSPACE + "agent-get", agent)
            granted = await call(
                _WORKSPACE + "agent-configure",
                {
                    **agent,
                    "expected_revision": initial["revision"],
                    "override": initial["selected"],
                    "read_roots": [str(work), str(revoked)],
                    "write_roots": [str(work), str(revoked)],
                },
            )
            configured = await call(
                _WORKSPACE + "agent-configure",
                {
                    **agent,
                    "expected_revision": granted["revision"],
                    "override": granted["override"],
                    "read_roots": [str(work)],
                    "write_roots": [str(work)],
                },
            )
            saved_mounts = await call(_WORKSPACE + "list", project)
            await call(_AGENT + "start", agent)
            refs = [
                {"package": "ghrah.fs", "version": "0.1.0", "member": member}
                for member in ("read_file", "write_file")
            ]
            bindings = [{"name": ref["member"], "ref": ref} for ref in refs]
            for binding in bindings:
                await call(_AGENT + "ability-grant", {**agent, "ref": binding["ref"]})
                await call(_AGENT + "ability-bind", {**agent, **binding})
            scope = {**agent, "room_id": room.room_id, "branch_id": session.branch_id}
            (branch,) = (await call(_AGENT + "chain-branches", scope))["items"]
            scope["branch_id"] = branch["branch_id"]
            current = await call(_AGENT + "branch-configuration", scope)
            await call(
                _AGENT + "branch-configure",
                {
                    **scope,
                    "expected_head": current["head_node_id"],
                    "request_id": "select-tools",
                    "configuration": {
                        **current["configuration"],
                        "abilities": refs,
                        "tool_mode": "override",
                        "bindings": bindings,
                    },
                },
            )
            original_turn = await send(call, "old-write")
            previous = await approval(call, original_turn)
            await call(_AGENT + "stop", agent)
            await call(_RESPOND, previous)
            await _wait_state(database, original_turn, "resume_queued")
            assert not result.exists()

        legacy_plan = _legacy_plan_id(work, configured["revision"])
        with closing(sqlite3.connect(database)) as db, db:
            (prompt_json,) = db.execute(
                "SELECT prompt FROM human_input_requests WHERE request_id = ?",
                (previous["request_id"],),
            ).fetchone()
            prompt = json.loads(prompt_json)
            assert prompt["plan_id"] != legacy_plan
            prompt["plan_id"] = legacy_plan
            db.execute(
                "UPDATE human_input_requests SET prompt = ? WHERE request_id = ?",
                (json.dumps(prompt), previous["request_id"]),
            )
        manifest.write_text(source)

        async with _edition(manifest, {}, cwd=other_cwd) as call:
            await _wait_state(database, original_turn, "resume_queued")
            assert await call(_WORKSPACE + "list", project) == saved_mounts
            current = await call(_WORKSPACE + "agent-get", agent)
            for key in (
                "revision",
                "selected",
                "override",
                "next_start",
                "read_roots",
                "write_roots",
            ):
                assert current[key] == configured[key]
            await call(_AGENT + "start", agent)
            await _wait_state(database, original_turn, "completed")
            assert returned == [("old-write", {"error": "WORKSPACE_PLAN_CHANGED"})]
            assert not result.exists()
            await call(_RESPOND, previous)
            assert not result.exists()

            for call_id in ("read", "revoked-read", "revoked-write"):
                await _wait_state(database, await send(call, call_id), "completed")
            assert returned[1][1]["content"] == "旧挂载的内容"
            assert returned[2:] == [
                ("revoked-read", {"error": "ACCESS_DENIED"}),
                ("revoked-write", {"error": "ACCESS_DENIED"}),
            ]
            assert not (revoked / "result.txt").exists()

            await call(
                _WORKSPACE + "attach",
                {
                    **project,
                    "expected_revision": saved_mounts["revision"],
                    "request_id": "mount-parent",
                    "name": "原目录的父目录",
                    "path": str(parent),
                },
                expected_error="CONFLICT",
            )
            mounted = await call(
                _WORKSPACE + "attach",
                {
                    **project,
                    "expected_revision": saved_mounts["revision"],
                    "request_id": "mount-neighbor",
                    "name": "相邻目录",
                    "path": str(neighbor),
                },
            )
            assert not mounted["is_default"]
            current = await call(_WORKSPACE + "agent-get", agent)
            assert current["selected"] == configured["selected"]
            assert current["current"] == str(work)
            await _wait_state(database, await send(call, "neighbor-read"), "completed")
            assert returned[-1] == ("neighbor-read", {"error": "ACCESS_DENIED"})

            fresh_turn = await send(call, "fresh-write")
            await call(_RESPOND, await approval(call, fresh_turn))
            await _wait_state(database, fresh_turn, "completed")
            assert result.read_bytes() == _CONTENT.encode()
            assert returned[-1] == (
                "fresh-write",
                {"file_path": str(result), "bytes_written": len(_CONTENT.encode())},
            )
    finally:
        await server.cleanup()
