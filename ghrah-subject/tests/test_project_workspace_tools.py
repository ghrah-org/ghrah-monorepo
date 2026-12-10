import asyncio
import json

from aiohttp import web
from project_execution_fixture import model_edition
from test_project_execution import _create_agent, _edition, _wait_state
from test_project_managed_tools import _function, _reply

_AGENT = "project/project-agent-"
_TOOLS = ("list_directory", "read_file", "search_files")
_WORKSPACE = "project/workspace-agent-"


def _ref(member: str) -> dict:
    return {"package": "ghrah.fs", "version": "0.1.0", "member": member}


async def test_managed_room_workspace_reads_return_by_call_and_recheck_current_permissions(
    tmp_path,
):
    workspace = tmp_path / "workspace"
    work, extra, private = (workspace / name for name in ("work", "extra", "private"))
    foreign = tmp_path / "foreign-project"
    for folder in (work, extra, private, foreign):
        folder.mkdir(parents=True)
    for folder, text in (
        (work, "first\nWORK_MARKER\n"),
        (extra, "SECOND_MARKER\n"),
        (private, "PRIVATE_MARKER\n"),
        (foreign, "FOREIGN_MARKER\n"),
    ):
        (folder / "note.txt").write_text(text, encoding="utf-8")

    scenarios = {
        "工作区查询": (
            ("list", "list_directory", {"dir_path": "."}),
            ("read", "read_file", {"file_path": "note.txt"}),
            ("search", "search_files", {"path": ".", "pattern": "WORK_MARKER"}),
            ("extra", "read_file", {"file_path": str(extra / "note.txt")}),
        ),
        "越权路径": (
            ("private-list", "list_directory", {"dir_path": str(private)}),
            ("parent-read", "read_file", {"file_path": "../private/note.txt"}),
            ("foreign-search", "search_files", {"path": str(foreign), "pattern": "MARKER"}),
            ("write-denied", "write_file", {"file_path": "created.txt", "content": "禁止写入"}),
        ),
        "运行中撤销路径": (
            ("new-list", "list_directory", {"dir_path": str(extra)}),
            ("new-read", "read_file", {"file_path": str(extra / "note.txt")}),
            ("new-search", "search_files", {"path": str(extra), "pattern": "MARKER"}),
            ("still-readable", "read_file", {"file_path": "note.txt"}),
        ),
        "运行中撤销能力": (
            ("revoked", "read_file", {"file_path": "note.txt"}),
            ("still-listed", "list_directory", {"dir_path": "."}),
        ),
    }
    pause = {
        key: (asyncio.Event(), asyncio.Event()) for key in ("运行中撤销路径", "运行中撤销能力")
    }
    observed = {}

    async def infer(request):
        body = await request.json()
        messages = body["messages"]
        prompt = next(
            message["content"] for message in reversed(messages) if message["role"] == "user"
        )
        batch = scenarios[prompt]
        names = [tool["function"]["name"] for tool in body["tools"]]
        if messages[-1]["role"] == "tool":
            assert set(names) == (
                {"list_directory", "search_files"} if prompt == "运行中撤销能力" else set(_TOOLS)
            )
            ids = [call_id for call_id, _, _ in batch]
            assert [item["id"] for item in messages[-len(batch) - 1]["tool_calls"]] == ids
            results = messages[-len(batch) :]
            assert [item["tool_call_id"] for item in results] == ids
            observed[prompt] = {
                result["tool_call_id"]: json.loads(result["content"]) for result in results
            }
            return _reply(text=f"{prompt}已结算")
        assert set(names) == set(_TOOLS)
        if prompt in pause:
            arrived, release = pause[prompt]
            arrived.set()
            await release.wait()
        return _reply(
            calls=[_function(call_id, name, json.dumps(args)) for call_id, name, args in batch]
        )

    app = web.Application()
    app.router.add_post("/v1/chat/completions", infer)
    server = web.AppRunner(app, handler_cancellation=True)
    await server.setup()
    try:
        await web.TCPSite(server, "127.0.0.1", 0).start()
        manifest = model_edition(tmp_path, server.addresses[0][1])
        database = tmp_path / "core/core.sqlite3"
        async with _edition(manifest, {}) as call:
            agent, ((room, session), _) = await _create_agent(call, workspace)
            other = await call(
                "project/project-create", {"request_id": "foreign", "name": "外部项目"}
            )
            await call(
                "project/workspace-attach",
                {
                    "project_id": other["project_id"],
                    "request_id": "mount",
                    "expected_revision": 0,
                    "name": "外部目录",
                    "path": str(foreign),
                },
            )

            async def configure_paths(read_roots):
                current = await call(_WORKSPACE + "get", agent)
                await call(
                    _WORKSPACE + "configure",
                    {
                        **agent,
                        "expected_revision": current["revision"],
                        "override": {
                            "workspace_id": current["selected"]["workspace_id"],
                            "subpath": "work",
                        },
                        "read_roots": list(map(str, read_roots)),
                        "write_roots": [],
                    },
                )

            await configure_paths([work, extra])
            for member in _TOOLS:
                await call(_AGENT + "ability-grant", {**agent, "ref": _ref(member)})
                await call(_AGENT + "ability-bind", {**agent, "ref": _ref(member), "name": member})
            scope = {**agent, "session_id": session.session_id}
            (branch,) = (await call(_AGENT + "chain-branches", scope))["items"]
            scope["branch_id"] = branch["branch_id"]
            baseline = await call(_AGENT + "branch-configuration", scope)
            assert {item["name"]: item["reason"] for item in baseline["tools"]} == dict.fromkeys(
                _TOOLS, "TOOL_NOT_SELECTED"
            )
            await call(
                _AGENT + "branch-configure",
                {
                    **scope,
                    "request_id": "invalid-selection",
                    "expected_head": baseline["head_node_id"],
                    "configuration": {
                        **baseline["configuration"],
                        "bindings": [{"name": "read_file", "ref": _ref("read_file")}],
                    },
                },
                expected_error="INVALID_TOOL_SELECTION",
            )
            await call(
                _AGENT + "branch-configure",
                {
                    **scope,
                    "request_id": "select",
                    "expected_head": baseline["head_node_id"],
                    "configuration": {
                        **baseline["configuration"],
                        "abilities": [_ref(member) for member in _TOOLS],
                        "bindings": [{"name": member, "ref": _ref(member)} for member in _TOOLS],
                    },
                },
            )
            updated = await call(_AGENT + "branch-configuration", scope)
            assert [item["name"] for item in updated["tools"] if item["declared"]] == list(_TOOLS)
            await call(_AGENT + "start", agent)
            address = {"project_id": room.project_id, "room_id": room.room_id}

            async def send(prompt):
                result = await call(
                    "/api/project-room/messages",
                    {
                        **address,
                        "agent_id": agent["agent_id"],
                        "client_request_id": f"step-{list(scenarios).index(prompt)}",
                        "text": prompt,
                    },
                )
                return result["deliveries"][0]["turn_id"]

            async def settled(turn_id, prompt, expected_errors):
                await _wait_state(database, turn_id, "completed")
                transcript = await call("/api/project-room/transcript", address)
                turn = next(item for item in transcript["turns"] if item["turn_id"] == turn_id)
                assert turn["reply"]["text"] == f"{prompt}已结算"
                assert turn["tool_calls"] == [
                    {
                        "call_id": call_id,
                        "name": member,
                        "state": "failed" if call_id in expected_errors else "completed",
                        "error": expected_errors.get(call_id),
                    }
                    for call_id, member, _ in scenarios[prompt]
                ]
                assert {
                    call_id: value["error"]
                    for call_id, value in observed[prompt].items()
                    if "error" in value
                } == expected_errors

            prompt = "工作区查询"
            await settled(await send(prompt), prompt, {})
            success = observed[prompt]
            assert [item["name"] for item in success["list"]["entries"]] == ["note.txt"]
            assert success["read"]["content"] == "first\nWORK_MARKER\n"
            assert success["extra"]["content"] == "SECOND_MARKER\n"
            assert success["search"]["matches"] == [
                {"file": str(work / "note.txt"), "line": 2, "text": "WORK_MARKER"}
            ]

            prompt = "越权路径"
            await settled(
                await send(prompt),
                prompt,
                {
                    "private-list": "ACCESS_DENIED",
                    "parent-read": "ACCESS_DENIED",
                    "foreign-search": "ACCESS_DENIED",
                    "write-denied": "ABILITY_DENIED",
                },
            )
            assert not (work / "created.txt").exists()

            prompt = "运行中撤销路径"
            awaiting, release = pause[prompt]
            turn_id = await send(prompt)
            await asyncio.wait_for(awaiting.wait(), 5)
            await configure_paths([work])
            release.set()
            await settled(
                turn_id,
                prompt,
                dict.fromkeys(("new-list", "new-read", "new-search"), "ACCESS_DENIED"),
            )
            assert observed[prompt]["still-readable"]["content"] == success["read"]["content"]

            prompt = "运行中撤销能力"
            awaiting, release = pause[prompt]
            turn_id = await send(prompt)
            await asyncio.wait_for(awaiting.wait(), 5)
            await call(_AGENT + "ability-revoke", {**agent, "ref": _ref("read_file")})
            release.set()
            await settled(turn_id, prompt, {"revoked": "ABILITY_DENIED"})
            assert observed[prompt]["still-listed"] == success["list"]
    finally:
        await server.cleanup()
