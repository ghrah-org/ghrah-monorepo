"""两个 Project Agent 使用相同工具和物理目录，分别裁定一次运行的读写范围。"""

import json

from aiohttp import web
from project_execution_fixture import model_edition
from test_project_execution import _create_agent, _edition, _wait_delivery, _wait_state
from test_project_managed_tools import _function, _reply

_AGENT = "project/project-agent-"
_WS = "project/workspace-"
_ROOM = "/api/project-room/"


async def test_multi_workspace_and_shared_directory_through_room(tmp_path):
    shared, scratch = tmp_path / "shared", tmp_path / "scratch"
    for folder in (shared, scratch):
        folder.mkdir()
        (folder / "note").write_text(folder.name)
    database = tmp_path / "core/core.sqlite3"
    observed = {}
    actions = {
        "other": ("read_file", {"file_path": str(scratch / "note")}),
        "blocked": ("write_file", {"file_path": "note", "content": "denied"}),
        "allowed": ("write_file", {"file_path": "note", "content": "edited"}),
        **{
            name: ("read_file", {"file_path": "note"})
            for name in ("before", "after", "switched", "again")
        },
    }

    async def infer(request):
        messages = (await request.json())["messages"]
        last = messages[-1]
        if last["role"] == "tool":
            observed[last["tool_call_id"]] = json.loads(last["content"])
            return _reply(text="完成")
        key = last["content"]
        name, arguments = actions[key]
        return _reply(calls=[_function(key, name, json.dumps(arguments))])

    app = web.Application()
    app.router.add_post("/v1/chat/completions", infer)
    server = web.AppRunner(app)
    await server.setup()
    try:
        await web.TCPSite(server, "127.0.0.1", 0).start()
        manifest = model_edition(tmp_path, server.addresses[0][1])
        async with _edition(manifest, {}) as call:

            async def setup(prefix, folders, read_only):
                agent, ((room, _), _) = await _create_agent(call, None, prefix=prefix)
                project = {"project_id": agent["project_id"]}
                for revision, folder in enumerate(folders):
                    await call(
                        _WS + "attach",
                        {
                            **project,
                            "request_id": folder.name,
                            "name": folder.name,
                            "path": str(folder),
                            "expected_revision": revision,
                            "read_only": read_only,
                        },
                    )
                listing = await call(_WS + "list", project)
                mounts = {row["name"]: row["workspace_id"] for row in listing["items"]}
                assert set(mounts) == {folder.name for folder in folders}
                roots = list(map(str, folders))
                await call(
                    _WS + "agent-configure",
                    {
                        **agent,
                        "expected_revision": listing["revision"],
                        "override": None,
                        "read_roots": roots,
                        "write_roots": roots,
                    },
                )
                for name in ("read_file", "write_file"):
                    ref = {"package": "ghrah.fs", "version": "0.1.0", "member": name}
                    await call(_AGENT + "ability-grant", {**agent, "ref": ref})
                    await call(_AGENT + "ability-bind", {**agent, "ref": ref, "name": name})
                await call(_AGENT + "start", agent)
                return {**agent, "room_id": room.room_id}, mounts

            async def send(target, key, *, approve=False):
                receipt = await call(
                    _ROOM + "messages", {**target, "client_request_id": key, "text": key}
                )
                turn_id = await _wait_delivery(database, receipt["deliveries"][0]["delivery_id"])
                if approve:
                    await _wait_state(database, turn_id, "paused")
                    transcript = await call(
                        _ROOM + "transcript",
                        {
                            "project_id": target["project_id"],
                            "room_id": target["room_id"],
                        },
                    )
                    prompt = next(
                        t["human_input"] for t in transcript["turns"] if t["turn_id"] == turn_id
                    )
                    assert prompt["file_path"] == str(shared / "note")
                    await call(
                        _ROOM + "respond",
                        {
                            **target,
                            "request_id": prompt["request_id"],
                            "kind": "workspace_write",
                            "answers": {"approve": True},
                        },
                    )
                await _wait_state(database, turn_id, "completed")
                return observed[key]

            editor, mounts = await setup("edit", [shared, scratch], False)
            reviewer, view = await setup("review", [shared], True)
            assert mounts["shared"] != view["shared"]
            assert (await send(editor, "before"))["content"] == "shared"
            assert await send(editor, "other") == {"error": "ACCESS_DENIED"}
            assert await send(reviewer, "blocked") == {"error": "ACCESS_DENIED"}
            assert (shared / "note").read_text() == "shared"
            assert (await send(editor, "allowed", approve=True))["bytes_written"] == 6
            assert (await send(reviewer, "after"))["content"] == "edited"

            agent = {key: editor[key] for key in ("project_id", "agent_id")}
            current = await call(_WS + "agent-get", agent)
            assert current["current_workspace_id"] == mounts["shared"]
            await call(
                _WS + "set-default",
                {
                    "project_id": agent["project_id"],
                    "expected_revision": current["revision"],
                    "workspace_id": mounts["scratch"],
                },
            )
            assert (await send(editor, "again"))["content"] == "edited"
            await call(_AGENT + "stop", agent)
            await call(_AGENT + "start", agent)
            assert (await send(editor, "switched"))["content"] == "scratch"
            assert (await call(_WS + "agent-get", agent))["current_workspace_id"] == mounts[
                "scratch"
            ]
    finally:
        await server.cleanup()
