import asyncio
from contextlib import closing
from pathlib import Path
from runpy import run_path

import pytest
import yaml
from aiohttp import web
from ghrah.ability.package.import_mcp import read_mcp_declaration
from ghrah.ability.package.installer import install_package, prepare_mcp
from ghrah.ability.package.lock import read_lock
from ghrah_core import open_core
from ghrah_core.ability.builtin.core_tools import core_tools
from ghrah_core.ability.builtin.fs_tools import FilesystemScope, FilesystemTools
from ghrah_core.ability.package.library import AbilityLibrary
from ghrah_core.ability.records import AbilityPackage, ToolRef, ToolSpec
from ghrah_core.agents.directory import AgentTemplate
from ghrah_core.agents.termination import TurnCompletion
from ghrah_core.agents.turn_executor import ToolCall
from ghrah_core.communication.records import DeliveryState
from ghrah_core.communication.submission import Submission
from ghrah_core.errors import CoreError
from ghrah_core.mcp.runtime import Endpoint, McpTools


async def test_filesystem_respects_scopes_and_rechecks_approval(tmp_path):
    root = tmp_path / "workspace"
    root.mkdir()
    note = root / "note.txt"
    note.write_text("first\nsecond\n")
    (root / "linked").symlink_to(tmp_path / "outside")
    (tmp_path / "outside").write_text("outside")
    with open_core(tmp_path / "core.sqlite3", templates=(AgentTemplate("test"),)) as core:
        agent = core.agents.create("甲", "test")
        run = core.agents.attach_run(agent.agent_id, "run-1")
        key = ToolRef("ghrah.fs", "0.1.0", "write_file")

        async def approve(_run, _operation, paths):
            assert all(Path(path).is_relative_to(root.resolve()) for path in paths)
            if revoke:
                core.abilities.revoke(agent.agent_id, key)
            return allow

        scopes = {agent.agent_id: FilesystemScope(root, writable=True)}
        library = AbilityLibrary(
            core, None, core_tools, filesystem=FilesystemTools(scopes, approve)
        )
        try:

            async def call(operation, arguments):
                ref = ToolRef("ghrah.fs", "0.1.0", operation)
                core.abilities.grant(agent.agent_id, ref)
                return await core.abilities.execute_granted(run, ref, arguments)

            content = await call("read_file", {"file_path": "note.txt", "offset": 1, "limit": 1})
            assert content["content"] == "2: second"
            result = await call("list_directory", {"dir_path": ".", "limit": 1})
            assert result["entries"][0]["name"] == "note.txt"
            assert (
                len((await call("search_files", {"path": ".", "pattern": "sec.nd"}))["matches"])
                == 1
            )
            for path in ("linked", "../outside"):
                with pytest.raises(CoreError):
                    await call("read_file", {"file_path": path})
            allow = revoke = False
            with pytest.raises(CoreError, match="未获批准"):
                await call("write_file", {"file_path": "write.txt", "content": "写入"})
            assert not (root / "write.txt").exists()
            allow = revoke = True
            with pytest.raises(CoreError, match="授权已改变"):
                await call("write_file", {"file_path": "write.txt", "content": "写入"})
            assert not (root / "write.txt").exists()
            revoke = False
            await call("write_file", {"file_path": "write.txt", "content": "写入"})
            assert (root / "write.txt").read_text() == "写入"
            await call(
                "edit_file", {"file_path": "write.txt", "old_str": "写入", "new_str": "更新"}
            )
            await call(
                "move_file", {"source_path": "write.txt", "destination_path": "sub/next.txt"}
            )
            assert (root / "sub" / "next.txt").read_text() == "更新"
            await call("delete_file", {"file_path": "sub/next.txt"})
            assert not (root / "sub" / "next.txt").exists()
            other = core.agents.create("乙", "test")
            other_run = core.agents.attach_run(other.agent_id, "run-2")
            read_ref = ToolRef("ghrah.fs", "0.1.0", "read_file")
            core.abilities.grant(other.agent_id, read_ref)
            with pytest.raises(CoreError, match="文件权限不足"):
                await core.abilities.execute_granted(other_run, read_ref, {"file_path": "note.txt"})
        finally:
            library.close()


async def test_plain_conversation_requires_model_support_and_explicit_grant(tmp_path):
    class Model:
        def __init__(self, *, supports_conversation):
            self.supports_conversation = supports_conversation

        async def step(self, _context, tools):
            assert not tools
            return "普通对话"

    conversation = ToolRef("ghrah.core", "0.1.0", "conversation")
    with (
        open_core(tmp_path / "core.sqlite3", templates=(AgentTemplate("test"),)) as core,
        closing(AbilityLibrary(core, None, core_tools)),
    ):
        agent = core.agents.create("甲", "test")
        run = core.agents.attach_run(agent.agent_id, "run-1")
        (session,) = core.agents.sessions(agent.agent_id)
        for index, (granted, capable) in enumerate(
            [(False, True), (True, False), (True, True), (False, True)]
        ):
            core.abilities.apply_template_grants(agent.agent_id, [conversation] if granted else [])
            if granted:
                with pytest.raises(CoreError, match="没有工具入口"):
                    core.abilities.bind(agent.agent_id, "conversation", conversation)
            core.messages.accept_external(
                "room",
                core.messages.default_target(agent.agent_id, session.session_id),
                Submission(f"message-{index}", "开始"),
            )
            turn = await core.run_next(run, Model(supports_conversation=capable))
            if granted and capable:
                assert turn.reply.text == "普通对话"
            else:
                assert turn.delivery.state == DeliveryState.FAILED
                assert turn.delivery.error == "CONVERSATION_UNAVAILABLE"
            assert await core.run_next(run, Model(supports_conversation=capable)) is None


async def test_explicit_end_task_tool_and_alternative_completion_settle_once(tmp_path):
    class Model:
        supports_conversation = False

        def __init__(self, *calls):
            self.calls = iter(calls)

        async def step(self, _context, _tools):
            return next(self.calls)

    async def alternate(_run, _arguments):
        return TurnCompletion("后处理已接收")

    end = ToolRef("ghrah.core", "0.1.0", "end_task")
    info = ToolRef("ghrah.core", "0.1.0", "session_info")
    custom = ToolRef("example.handoff", "1.0.0", "complete")
    with (
        open_core(
            tmp_path / "core.sqlite3", templates=(AgentTemplate("test"),), tools={custom: alternate}
        ) as core,
        closing(AbilityLibrary(core, None, core_tools)),
    ):
        agent = core.agents.create("甲", "test")
        run = core.agents.attach_run(agent.agent_id, "run-1")
        (session,) = core.agents.sessions(agent.agent_id)

        def submit(request_id):
            core.messages.accept_external(
                "room",
                core.messages.default_target(agent.agent_id, session.session_id),
                Submission(request_id, "开始"),
            )

        for index, granted in enumerate((False, True)):
            if granted:
                core.abilities.apply_template_grants(agent.agent_id, [end])
            assert core.abilities.tools(run) == ()
            submit(f"unbound-{index}")
            turn = await core.run_next(run, Model(ToolCall("finish", "finish", {})))
            assert turn.delivery.error == "ABILITY_DENIED"

        core.abilities.bind(agent.agent_id, "finish", end)
        core.abilities.grant(agent.agent_id, info)
        core.abilities.bind(agent.agent_id, "info", info)
        core.abilities.catalog.install(
            AbilityPackage(custom.package, custom.version, (ToolSpec(custom.member, "后处理"),))
        )
        core.abilities.grant(agent.agent_id, custom)
        core.abilities.bind(agent.agent_id, "handoff", custom)

        cases = [
            ([ToolCall("finish", "finish", {"summary": "摘要"}, "当前")], "当前"),
            ([ToolCall("finish", "finish", {"summary": "摘要"})], "摘要"),
            (
                [ToolCall("info", "info", {}, "累计"), ToolCall("finish", "finish", {})],
                "累计",
            ),
            ([ToolCall("finish", "finish", {})], "Task completed"),
            ([ToolCall("handoff", "handoff", {})], "后处理已接收"),
        ]
        for index, (calls, expected) in enumerate(cases):
            submit(f"configured-{index}")
            model = Model(*calls)
            turn = await core.run_next(run, model)
            assert turn.reply.text == expected
            assert await core.run_next(run, model) is None


def test_old_skill_names_and_declared_text_resources(tmp_path):
    fixtures = run_path(str(Path(__file__).parent / "fixtures/install_ability.py"))
    root = tmp_path / "installed"
    fixtures["install_fixture"](root, "1.0.0")
    with open_core(tmp_path / "core.sqlite3", templates=(AgentTemplate("test"),)) as core:
        agent = core.agents.create("甲", "test")
        library = AbilityLibrary(core, root, core_tools)
        try:
            ref = ToolRef("example.report", "1.0.0", "report-guide")
            core.abilities.grant(agent.agent_id, ref)
            address = "read: example/report/1.0.0/skills/report-guide/SKILL.md"
            for name in ("report-guide", "report/report-guide", address):
                assert "包内技能正文" in library.resolve_skill(agent.agent_id, name)["content"]
            for path, role in (
                ("assets/example.md", "asset"),
                ("references/example.md", "reference"),
            ):
                data = library.resolve_skill(agent.agent_id, address, path)
                assert data["member"] == f"skill/report-guide/{role}/example"
                assert data["path"].endswith(path)
            with pytest.raises(CoreError, match="相对路径无效"):
                library.resolve_skill(agent.agent_id, address, "../review-guide/SKILL.md")
            core.abilities.revoke(agent.agent_id, ref)
            with pytest.raises(CoreError, match="没有唯一获授权"):
                library.resolve_skill(agent.agent_id, address)
        finally:
            library.close()


async def test_mcp_snapshot_calls_fixed_server_and_reconnects(tmp_path, unused_tcp_port):
    fixtures = run_path(str(Path(__file__).parent / "fixtures/install_ability.py"))
    root = tmp_path / "installed"
    fixtures["install_mcp_fixture"](root)
    calls = []

    async def endpoint(request):
        if request.method == "DELETE":
            return web.Response(status=204)
        message = await request.json()
        method = message["method"]
        if "id" not in message:
            return web.Response(status=202)
        if method == "initialize":
            calls.append("initialize")
            result = {
                "protocolVersion": message["params"]["protocolVersion"],
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "fixture", "version": "1"},
            }
        elif method == "tools/call":
            assert message["params"]["name"] == "render_document"
            value = message["params"]["arguments"]["text"]
            calls.append(value)
            if value == "slow":
                await asyncio.sleep(0.7)
            result = {"content": [{"type": "text", "text": value}], "isError": value == "failed"}
        elif method == "tools/list":
            assert message.get("params", {}).get("cursor") in {None, "second-page"}
            result = {
                "tools": [
                    {
                        "name": "render_document",
                        "inputSchema": {
                            "type": "object",
                            "properties": {"text": {"type": "string"}},
                            "required": ["text"],
                            "additionalProperties": False,
                        },
                        "annotations": {"readOnlyHint": True},
                    }
                ]
            }
            if not message.get("params", {}).get("cursor"):
                result = {"tools": [], "nextCursor": "second-page"}
        else:
            raise AssertionError(method)
        return web.json_response({"jsonrpc": "2.0", "id": message["id"], "result": result})

    application = web.Application()
    application.router.add_route("*", "/mcp", endpoint)
    runner = web.AppRunner(application)
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", unused_tcp_port).start()
    try:
        with open_core(tmp_path / "core.sqlite3", templates=(AgentTemplate("test"),)) as core:
            agent = core.agents.create("甲", "test")
            run = core.agents.attach_run(agent.agent_id, "run-1")
            mcp = McpTools({"demo": Endpoint(f"http://127.0.0.1:{unused_tcp_port}/mcp")})
            library = AbilityLibrary(core, root, core_tools, mcp=mcp)
            try:
                ref = ToolRef("mcp.demo", "1.0.0", "render")
                core.abilities.grant(agent.agent_id, ref)
                assert library.member_status(ref) == "mcp"
                for value in ("one", "two"):
                    result = await core.abilities.execute_granted(run, ref, {"text": value})
                    assert result == {"content": value}
                with pytest.raises(CoreError, match="执行失败"):
                    await core.abilities.execute_granted(run, ref, {"text": "failed"})
                with pytest.raises(CoreError, match="未完成"):
                    await core.abilities.execute_granted(run, ref, {"text": "slow"})
                core.abilities.revoke(agent.agent_id, ref)
                with pytest.raises(CoreError, match="授权已失效"):
                    await core.abilities.execute_granted(run, ref, {"text": "denied"})
                assert calls == [
                    "initialize",
                    "one",
                    "initialize",
                    "two",
                    "initialize",
                    "failed",
                    "initialize",
                    "slow",
                ]
                source = tmp_path / "mcp-source"
                source.mkdir()
                header = yaml.safe_load((root / "mcp/demo/1.0.0/ability.yaml").read_text())
                header["identity"]["version"] = "2.0.0"
                (source / "ability.yaml").write_text(yaml.safe_dump(header))
                declaration = read_mcp_declaration(source, header, "demo.zip")
                with pytest.raises(CoreError, match="部署配置"):
                    await mcp.discover("unknown")
                package = prepare_mcp(declaration, await mcp.discover(declaration.server))
                assert install_package(root, package)["version"] == "2.0.0"
                lock = read_lock(root / "mcp/demo/2.0.0.lock.yaml")
                assert lock.mcp and not lock.mcp.stale
                library.reload()
                assert (
                    library.member_status(ToolRef("mcp.demo", "2.0.0", "render_document")) == "mcp"
                )
            finally:
                library.close()
    finally:
        await runner.cleanup()
