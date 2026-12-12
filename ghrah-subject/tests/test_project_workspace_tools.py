import asyncio
import json

import pytest
from aiohttp import web
from project_execution_fixture import model_edition
from test_project_execution import _create_agent, _edition, _wait_delivery, _wait_state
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
        "撤权后新领取": (("next-list", "list_directory", {"dir_path": "."}),),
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
        expected_names = set(_TOOLS)
        if prompt == "撤权后新领取" or (
            prompt == "运行中撤销能力" and messages[-1]["role"] == "tool"
        ):
            expected_names.remove("read_file")
        assert set(names) == expected_names
        if messages[-1]["role"] == "tool":
            ids = [call_id for call_id, _, _ in batch]
            assert [item["id"] for item in messages[-len(batch) - 1]["tool_calls"]] == ids
            results = messages[-len(batch) :]
            assert [item["tool_call_id"] for item in results] == ids
            observed[prompt] = {
                result["tool_call_id"]: json.loads(result["content"]) for result in results
            }
            return _reply(text=f"{prompt}已结算")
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
            scope = {**agent, "room_id": room.room_id, "branch_id": session.branch_id}
            (branch,) = (await call(_AGENT + "chain-branches", scope))["items"]
            scope["branch_id"] = branch["branch_id"]
            baseline = await call(_AGENT + "branch-configuration", scope)
            assert baseline["configuration"]["tool_mode"] == "inherit"
            assert [item["name"] for item in baseline["tools"] if item["declared"]] == list(_TOOLS)
            await call(
                _AGENT + "branch-configure",
                {
                    **scope,
                    "request_id": "invalid-selection",
                    "expected_head": baseline["head_node_id"],
                    "configuration": {
                        **baseline["configuration"],
                        "tool_mode": "override",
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
                        "tool_mode": "override",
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
                return await _wait_delivery(database, result["deliveries"][0]["delivery_id"])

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
            prompt = "撤权后新领取"
            await settled(await send(prompt), prompt, {})
    finally:
        await server.cleanup()


@pytest.mark.parametrize("executor_enabled", [True, False], ids=["workspace", "no-executor"])
async def test_project_text_and_branch_info_survive_unavailable_workspace(
    tmp_path, executor_enabled
):
    workspace = tmp_path / "workspace"
    offline = tmp_path / "workspace-offline"
    workspace.mkdir()
    (workspace / "note.txt").write_text("Workspace 已恢复", encoding="utf-8")
    effect_calls = {
        "list_directory": {"dir_path": "."},
        "read_file": {"file_path": "note.txt"},
        "search_files": {"path": ".", "pattern": "已恢复"},
        "write_file": {"file_path": "must-not-write", "content": "unused"},
        "execute_command": {"command": "pwd"},
    }
    refs = {
        "branch_info": {"package": "ghrah.core", "version": "0.1.0", "member": "branch_info"},
        **{name: _ref(name) for name in effect_calls if name != "execute_command"},
        "execute_command": {**_ref("execute_command"), "package": "ghrah.shell"},
    }
    scenarios = {
        "未挂载查询": "absent",
        "挂载后读取": "mounted",
        "目录掉线查询": "offline",
        "恢复后读取": "restored",
        "执行端口缺失查询": "no-executor",
    }
    declarations = []
    results = {}

    async def infer(request):
        body = await request.json()
        messages = body["messages"]
        prompt = next(msg["content"] for msg in reversed(messages) if msg["role"] == "user")
        if prompt.endswith("文本"):
            assert "tools" not in body
            return _reply(text=prompt)
        declarations.append(body["tools"])
        selected = (
            {"read_file": effect_calls["read_file"]} if prompt.endswith("读取") else effect_calls
        )
        calls = {"branch_info": {}, **selected}
        if messages[-1]["role"] != "tool":
            return _reply(
                calls=[
                    _function(f"{scenarios[prompt]}-{name}", name, json.dumps(args))
                    for name, args in calls.items()
                ]
            )
        output = messages[-len(calls) :]
        assert [msg["tool_call_id"] for msg in output] == [
            f"{scenarios[prompt]}-{name}" for name in calls
        ]
        results[prompt] = {
            name: json.loads(msg["content"]) for name, msg in zip(calls, output, strict=True)
        }
        return _reply(text=prompt)

    app = web.Application()
    app.router.add_post("/v1/chat/completions", infer)
    server = web.AppRunner(app)
    await server.setup()
    try:
        await web.TCPSite(server, "127.0.0.1", 0).start()
        manifest = model_edition(tmp_path, server.addresses[0][1])
        if not executor_enabled:
            manifest.write_text(
                manifest.read_text().replace('executor_target = "core-abilities"\n', "")
            )
        database = tmp_path / "core/core.sqlite3"
        async with _edition(manifest, {}) as call:
            agent, ((room, session), (text_room, text_session)) = await _create_agent(call, None)
            for name, ref in refs.items():
                await call(_AGENT + "ability-grant", {**agent, "ref": ref})
                await call(_AGENT + "ability-bind", {**agent, "ref": ref, "name": name})
            scope = {**agent, "room_id": room.room_id, "branch_id": session.branch_id}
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
                        "abilities": list(refs.values()),
                        "tool_mode": "override",
                        "bindings": [{"name": name, "ref": ref} for name, ref in refs.items()],
                    },
                },
            )
            configured = await call(_AGENT + "branch-configuration", scope)
            text_scope = {
                **agent,
                "room_id": text_room.room_id,
                "branch_id": text_session.branch_id,
            }
            (text_branch,) = (await call(_AGENT + "chain-branches", text_scope))["items"]
            text_scope["branch_id"] = text_branch["branch_id"]
            baseline = await call(_AGENT + "branch-configuration", text_scope)
            await call(
                _AGENT + "branch-configure",
                {
                    **text_scope,
                    "request_id": "pure-text",
                    "expected_head": baseline["head_node_id"],
                    "configuration": {**baseline["configuration"], "tool_mode": "text_only"},
                },
            )
            assert {
                item["name"]: item["executor_registered"]
                for item in configured["tools"]
                if item["declared"]
            } == {"branch_info": True, **dict.fromkeys(effect_calls, executor_enabled)}

            async def send(target, prompt, key):
                address = {"project_id": target.project_id, "room_id": target.room_id}
                sent = await call(
                    "/api/project-room/messages",
                    {
                        **address,
                        "agent_id": agent["agent_id"],
                        "client_request_id": key,
                        "text": prompt,
                    },
                )
                turn_id = await _wait_delivery(database, sent["deliveries"][0]["delivery_id"])
                await _wait_state(database, turn_id, "completed")
                transcript = await call("/api/project-room/transcript", address)
                turn = next(item for item in transcript["turns"] if item["turn_id"] == turn_id)
                assert turn["reply"]["text"] == prompt
                return turn

            async def unavailable(key, stage):
                assert "tool_calls" not in await send(text_room, f"{stage}文本", f"{key}-text")
                prompt = f"{stage}查询"
                turn = await send(room, prompt, key)
                assert results[prompt].pop("branch_info")["agent"]["name"]
                assert results[prompt] == dict.fromkeys(effect_calls, {"error": "TOOL_UNAVAILABLE"})
                assert {item["name"]: item["error"] for item in turn["tool_calls"]} == {
                    "branch_info": None,
                    **dict.fromkeys(effect_calls, "TOOL_UNAVAILABLE"),
                }
                return turn["instance_id"]

            async def available(key, stage):
                prompt = f"{stage}读取"
                turn = await send(room, prompt, key)
                assert results[prompt]["branch_info"]["agent"]["name"]
                assert results[prompt]["read_file"]["content"] == "Workspace 已恢复"
                return turn["instance_id"]

            await call(_AGENT + "start", agent)
            assert (await call(_WORKSPACE + "get", agent))["current"] is None
            instance = await unavailable("absent", "未挂载")
            assert (await call(_WORKSPACE + "get", agent))["current"] is None
            await call(
                "project/workspace-attach",
                {
                    "project_id": agent["project_id"],
                    "path": str(workspace),
                    "name": "工作区",
                    "expected_revision": 0,
                    "request_id": "workspace",
                },
            )
            current = await call(_WORKSPACE + "get", agent)
            await call(
                _WORKSPACE + "configure",
                {
                    **agent,
                    "expected_revision": current["revision"],
                    "override": None,
                    "read_roots": [str(workspace)],
                    "write_roots": [str(workspace)],
                },
            )
            assert (await call(_WORKSPACE + "get", agent))["current"] is None
            if executor_enabled:
                assert await available("mounted", "挂载后") == instance
                assert (await call(_WORKSPACE + "get", agent))["current"] == str(workspace)
                workspace.rename(offline)
                assert await unavailable("offline", "目录掉线") == instance
                offline.rename(workspace)
                assert await available("restored", "恢复后") == instance
                await call(_AGENT + "stop", agent)
            else:
                assert await unavailable("no-executor", "执行端口缺失") == instance
            assert (await call(_WORKSPACE + "get", agent))["current"] is None
            assert not (workspace / "must-not-write").exists()
            assert declarations and all(schema == declarations[0] for schema in declarations)
            assert {item["function"]["name"] for item in declarations[0]} == refs.keys()
    finally:
        await server.cleanup()


async def test_branch_tool_batch_requires_separate_agent_binding_permission(tmp_path):
    manifest = model_edition(tmp_path, 1)
    binding = '"project_agent_ability_bind", '
    document = manifest.read_text()
    assert document.count(binding) == 2
    manifest.write_text(document.replace(binding, "", 1))
    async with _edition(manifest, {}) as call:
        agent, ((room, session), _) = await _create_agent(call, None)
        scope = {**agent, "room_id": room.room_id, "branch_id": session.branch_id}
        (branch,) = (await call(_AGENT + "chain-branches", scope))["items"]
        scope["branch_id"] = branch["branch_id"]
        initial = await call(_AGENT + "branch-configuration", scope)
        assert initial["tool_selection_editable"] is False
        change = {
            **scope,
            "expected_head": initial["head_node_id"],
            "request_id": "change-branch",
            "configuration": {**initial["configuration"], "system_prompt": "可以编辑分支"},
        }
        await call(
            _AGENT + "branch-configure",
            {**change, "tool_selection": []},
            expected_error="ACCESS_DENIED",
        )
        await call(
            _AGENT + "branch-configure",
            {**change, "configuration": {**change["configuration"], "tool_mode": "text_only"}},
            expected_error="ACCESS_DENIED",
        )
        assert await call(_AGENT + "branch-configuration", scope) == initial
        saved = await call(_AGENT + "branch-configure", change)
        assert saved["changed"]
