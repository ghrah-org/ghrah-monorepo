import asyncio
import sqlite3
from contextlib import closing

import pytest
from aiohttp import web
from ghrah.legacy.communication.submission import Submission
from ghrah.legacy.core import open_core
from ghrah.legacy.errors import CoreError
from project_execution_fixture import model_edition
from test_project_execution import _create_agent, _edition, _wait_delivery


async def test_agent_deletion_recovers_after_core_cleanup_and_keeps_history(tmp_path):
    async def infer(request):
        await request.json()
        return web.json_response({"choices": [{"message": {"content": "已答复"}}]})

    app = web.Application()
    app.router.add_post("/v1/chat/completions", infer)
    runner = web.AppRunner(app)
    await runner.setup()
    try:
        await web.TCPSite(runner, "127.0.0.1", 0).start()
        manifest = model_edition(tmp_path, runner.addresses[0][1])
        workspace = tmp_path / "workspace"
        workspace.mkdir()
        core = tmp_path / "core/core.sqlite3"
        async with _edition(manifest, {}) as call:
            agent, ((room, history), (other, other_history)) = await _create_agent(call, workspace)
            target = {**agent, "room_id": room.room_id}
            archived = {**agent, "room_id": other.room_id}
            third = await call(
                "project/room-create",
                {"project_id": room.project_id, "name": "已退出", "request_id": "third"},
            )
            exited = {**agent, "room_id": third["room_id"]}
            await call("project/room-member-add", {**exited, "expected_revision": 0})
            await call("project/room-member-remove", {**exited, "expected_revision": 1})

            async def revisions() -> list[int]:
                return [
                    (
                        await call(
                            "project/room-get",
                            {"project_id": room.project_id, "room_id": scope["room_id"]},
                        )
                    )["revision"]
                    for scope in (target, archived, exited)
                ]

            workspace_config = await call("project/workspace-agent-get", agent)
            await call(
                "project/workspace-agent-configure",
                {
                    **agent,
                    "expected_revision": workspace_config["revision"],
                    "override": workspace_config["override"],
                    "read_roots": [str(workspace)],
                    "write_roots": [str(workspace)],
                },
            )
            delete = {**agent, "expected_revision": 0, "confirm": True}
            request = {**target, "client_request_id": "original", "text": "保留历史"}
            messages = "/api/project-room/messages"
            delete_route = "project/project-agent-delete"
            await call(
                delete_route, {**delete, "confirm": False}, expected_error="INVALID_ARGUMENT"
            )
            await call(
                delete_route, {**delete, "expected_revision": 1}, expected_error="REVISION_CONFLICT"
            )
            with closing(sqlite3.connect(tmp_path / "subject/project.sqlite3")) as db:
                db.execute(
                    "CREATE TRIGGER fail_receipt BEFORE UPDATE ON room_turns "
                    "BEGIN SELECT RAISE(ABORT, 'receipt unavailable'); END"
                )
                await call(messages, request, expected_error="STORAGE_UNAVAILABLE")
                db.execute("DROP TRIGGER fail_receipt")
                switched = await call(
                    "/api/project-room/default-branch",
                    {**target, "branch_id": other_history.branch_id, "expected_revision": 1},
                )
                assert switched["default_branch_id"] != history.branch_id
                pending = await call(messages, request)
                assert not pending["created"] and pending["deliveries"][0]["turn_id"] is None
                assert pending["deliveries"][0]["branch_id"] == history.branch_id
                rows = await call(
                    "/api/project-room/transcript",
                    {"project_id": room.project_id, "room_id": room.room_id},
                )
                (queued,) = rows["turns"]
                assert queued["delivery_id"] == pending["deliveries"][0]["delivery_id"]
                assert queued["turn_id"] is None and queued["state"] == "pending"
                assert db.execute(
                    "SELECT room_id, turn_id, message_id FROM room_turns WHERE agent_id = ?",
                    (agent["agent_id"],),
                ).fetchall() == [
                    (room.room_id, pending["deliveries"][0]["turn_id"], pending["message_id"])
                ]
            await call(delete_route, delete, expected_error="AGENT_BUSY")
            assert await revisions() == [2, 1, 2]
            with closing(sqlite3.connect(tmp_path / "subject/project.sqlite3")) as db:
                assert not db.execute("SELECT 1 FROM agent_deletions").fetchall()
            await call("project/project-agent-start", agent)
            turn_id = await _wait_delivery(
                core, pending["deliveries"][0]["delivery_id"], "completed"
            )
            receipt = await call(messages, request)
            assert receipt["deliveries"][0]["turn_id"] == turn_id and turn_id
            await call(
                "project/room-archive",
                {"project_id": other.project_id, "room_id": other.room_id, "expected_revision": 1},
            )

            assert await revisions() == [2, 2, 2]
            workspace_db = (
                tmp_path / "subject/projects" / agent["project_id"] / ".ghrah-workspaces.sqlite3"
            )
            saved = workspace_db.with_suffix(".saved")
            workspace_db.rename(saved)
            workspace_db.symlink_to(saved)
            await call(delete_route, delete, expected_error="STORAGE_UNAVAILABLE")
            await call("project/project-agent-start", agent, expected_error="AGENT_RETIRED")
            await call(
                messages,
                {**request, "client_request_id": "blocked"},
                expected_error="ROOM_READ_ONLY",
            )
            assert await call(messages, request) == receipt
            with closing(sqlite3.connect(core)) as db:
                assert db.execute("SELECT finished FROM retired_agents").fetchall() == [(1,)]
                assert db.execute("SELECT 1 FROM agent_runs WHERE active = 1").fetchall() == []
                assert (
                    db.execute(
                        "SELECT 1 FROM sqlite_master WHERE type = 'table' "
                        "AND name = 'ability_grants'"
                    ).fetchall()
                    == []
                )

        workspace_db.unlink()
        saved.rename(workspace_db)
        with open_core(core) as runtime:
            for session in (history, other_history):
                branch = session
                with pytest.raises(CoreError) as rejected:
                    runtime.messages.accept_external(
                        "external", branch, Submission(f"new-{branch.branch_id}", "禁止新投递")
                    )
                assert rejected.value.code == "AGENT_RETIRED"
            with pytest.raises(CoreError) as rejected:
                runtime.agents.attach_run(agent["agent_id"], "replacement-run")
            assert rejected.value.code == "AGENT_RETIRED"
        async with _edition(manifest, {}) as call:
            async with asyncio.timeout(8):
                while True:
                    info = await call("project/project-agent-get", agent)
                    if info.get("deletion_state") == "deleted":
                        break
                    await asyncio.sleep(0.05)
            assert await revisions() == [3, 3, 2]
            assert info["runtime"]["desired_state"] == "stopped"
            assert info["core"]["model_endpoint"] is None
            with closing(sqlite3.connect(workspace_db)) as db:
                assert db.execute("SELECT 1 FROM agents").fetchall() == []
            assert await call(delete_route, delete) == {
                "agent_id": agent["agent_id"],
                "deleted": True,
            }
            assert await revisions() == [3, 3, 2]
            for scope in (target, archived, exited):
                members = {key: scope[key] for key in ("project_id", "room_id")}
                members["include_removed"] = True
                assert (await call("project/room-member-list", members))["items"] == []
            assert (
                await call(
                    "project/project-agent-list",
                    {
                        "project_id": agent["project_id"],
                        "include_archived": True,
                    },
                )
            )["items"] == []
            assert await call(messages, request) == receipt
            entries = await call(
                "project/project-agent-branch-transcript",
                {
                    **agent,
                    "room_id": room.room_id,
                    "branch_id": receipt["deliveries"][0]["branch_id"],
                },
            )
            assert entries["turns"][0]["reply"]["text"] == "已答复"
            await call("project/project-agent-start", agent, expected_error="AGENT_RETIRED")
            like = await call(
                "project/project-agent-create",
                {
                    "project_id": agent["project_id"],
                    "request_id": "replacement",
                    "name": info["name"],
                    "template_id": info["template_id"],
                    "template_revision": info["template_revision"],
                    "abilities": [],
                },
            )
            assert like["agent_id"] != agent["agent_id"]
    finally:
        await runner.cleanup()
