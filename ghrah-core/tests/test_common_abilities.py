import asyncio
from contextlib import closing
from dataclasses import asdict
from pathlib import Path
from runpy import run_path

import pytest
import yaml
from aiohttp import web
from ghrah.builtin_abilities import core_tools
from ghrah.legacy.ability.package.host import PackageHost
from ghrah.legacy.ability.package.import_mcp import read_mcp_declaration
from ghrah.legacy.ability.package.installer import install_package, prepare_mcp
from ghrah.legacy.ability.package.library import AbilityLibrary
from ghrah.legacy.ability.package.lock import read_lock
from ghrah.legacy.ability.records import AbilityPackage, ToolRef, ToolSpec
from ghrah.legacy.ability.system_entries import EXECUTE_TOOL
from ghrah.legacy.agents.entity.directory import AgentTemplate
from ghrah.legacy.agents.entity.model_usage import MeteredReply
from ghrah.legacy.agents.entity.termination import TurnCompletion
from ghrah.legacy.agents.entity.turn_state import ToolCall, ToolResult
from ghrah.legacy.agents.service.turn_signal import TurnSignal
from ghrah.legacy.communication.records import DeliveryState
from ghrah.legacy.communication.submission import Submission
from ghrah.legacy.core import open_core
from ghrah.legacy.errors import CoreError
from ghrah.legacy.mcp.runtime import Endpoint, McpTools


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
        for index, (granted, capable) in enumerate(
            [(False, True), (True, False), (True, True), (False, True)]
        ):
            core.abilities.apply_template_grants(agent.agent_id, [conversation] if granted else [])
            if granted:
                with pytest.raises(CoreError, match="没有工具入口"):
                    core.abilities.bind(agent.agent_id, "conversation", conversation)
            core.messages.accept_external(
                "room",
                core.messages.default_target(agent.agent_id),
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
    info = ToolRef("ghrah.core", "0.1.0", "branch_info")
    custom = ToolRef("example.handoff", "1.0.0", "complete")
    with (
        open_core(
            tmp_path / "core.sqlite3", templates=(AgentTemplate("test"),), tools={custom: alternate}
        ) as core,
        closing(AbilityLibrary(core, None, core_tools)),
    ):
        agent = core.agents.create("甲", "test")
        run = core.agents.attach_run(agent.agent_id, "run-1")

        def submit(request_id):
            core.messages.accept_external(
                "room",
                core.messages.default_target(agent.agent_id),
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
    schema_changed = False
    withdraw_during_list = False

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
            result = {
                "content": [{"type": "text", "text": value}],
                "structuredContent": {"content": value},
                "isError": value == "failed",
            }
        elif method == "tools/list":
            if withdraw_during_list and message.get("params", {}).get("cursor"):
                registry.withdraw(registry.resolve(ref).instance)
            assert message.get("params", {}).get("cursor") in {None, "second-page"}
            result = {
                "tools": [
                    {
                        "name": "render_document",
                        "inputSchema": {
                            "type": "object",
                            "properties": {"text": {"type": "string"}},
                            "required": ["text", "extra"] if schema_changed else ["text"],
                            "additionalProperties": False,
                        },
                        "annotations": {"readOnlyHint": True},
                        "outputSchema": {
                            "type": "object",
                            "properties": {"content": {"type": "string"}},
                            "required": ["content"],
                        },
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
            mcp = McpTools(
                {"demo": Endpoint(f"http://127.0.0.1:{unused_tcp_port}/mcp")},
                readonly={"demo": frozenset({"render_document"})},
            )
            library = AbilityLibrary(core, root, core_tools, mcp=mcp)
            try:
                ref = ToolRef("mcp.demo", "1.0.0", "render")
                registry = core.abilities.registry
                route = registry.resolve(ref)
                assert isinstance(route.host, PackageHost)
                core.abilities.grant(agent.agent_id, ref)
                assert library.member_status(ref) == "operation"
                assert library.member(ref)["member_source"] == "mcp"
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
                core.abilities.grant(agent.agent_id, ref)
                core.abilities.grant(agent.agent_id, EXECUTE_TOOL)
                core.abilities.grant(agent.agent_id, ToolRef("ghrah.core", "0.1.0", "conversation"))
                target = core.messages.default_target(agent.agent_id)

                class Forward:
                    managed_tool_calls = supports_tool_calls = supports_conversation = True

                    async def step_for_turn(self, inputs, tools, call_id):
                        assert [tool.ref for tool in tools] == [EXECUTE_TOOL]
                        if not isinstance(inputs[-1], ToolResult):
                            return MeteredReply(
                                call_id,
                                "test",
                                "model",
                                None,
                                None,
                                None,
                                (
                                    ToolCall(
                                        "mcp-origin",
                                        EXECUTE_TOOL.member,
                                        {
                                            "ref": asdict(ref),
                                            "arguments": {"text": "managed"},
                                        },
                                    ),
                                ),
                            )
                        assert inputs[-1] == ToolResult("mcp-origin", {"content": "managed"})
                        ids = [item.call_id for item in inputs if isinstance(item, ToolCall)]
                        assert len(ids) == len(set(ids))
                        assert ids == [
                            item.call_id for item in inputs if isinstance(item, ToolResult)
                        ]
                        return "完成"

                core.messages.accept_external("viewer", target, Submission("mcp", "MCP"))
                assert (
                    await core.run_claim(core.claim_next(run, 1), Forward(), TurnSignal())
                ).reply.text == "完成"
                schema_changed = True
                with pytest.raises(CoreError) as changed:
                    await core.abilities.execute_granted(run, ref, {"text": "must-not-dispatch"})
                assert changed.value.code == "MCP_DEFINITION_CHANGED"
                assert "must-not-dispatch" not in calls
                schema_changed = False
                core.abilities.revoke(agent.agent_id, ref)
                source = tmp_path / "mcp-source"
                source.mkdir()
                header = yaml.safe_load((root / "mcp/demo/1.0.0/ability.yaml").read_text())
                header["identity"]["version"] = "2.0.0"
                (source / "ability.yaml").write_text(
                    yaml.safe_dump(header), encoding="utf-8", newline="\n"
                )
                declaration = read_mcp_declaration(source, header, "demo.zip")
                with pytest.raises(CoreError, match="部署配置"):
                    await mcp.discover("unknown")
                package = prepare_mcp(declaration, await mcp.discover(declaration.server))
                assert install_package(root, package)["version"] == "2.0.0"
                lock = read_lock(root / "mcp/demo/2.0.0.lock.yaml")
                assert lock.mcp and not lock.mcp.stale
                library.reload()
                new_ref = ToolRef("mcp.demo", "2.0.0", "render_document")
                assert library.member_status(new_ref) == "operation"
                assert library.member_status(new_ref, agent.agent_id) is None
                snapshot = yaml.safe_load((root / "mcp/demo/2.0.0/ability.yaml").read_text())
                (member,) = snapshot["members"]
                assert member["type"] == "operation" and "axes" not in member
                assert member["data"]["mcp"]["tool"] == "render_document"
                assert registry.resolve(ref) is route
                assert registry.resolve(new_ref).instance != route.instance
                assert registry.withdraw(route.instance)
                core.abilities.grant(agent.agent_id, new_ref)
                ref = new_ref
                core.messages.accept_external("viewer", target, Submission("v2", "新版 MCP"))
                assert (
                    await core.run_claim(core.claim_next(run, 1), Forward(), TurnSignal())
                ).reply.text == "完成"
                assert calls.count("managed") == 2
                library.reload(refresh_connections=True)
                assert registry.online(new_ref)
                assert not registry.online(ToolRef("mcp.demo", "1.0.0", "render"))
                withdraw_during_list = True
                with pytest.raises(CoreError) as withdrawn:
                    await core.abilities.execute_granted(run, new_ref, {"text": "late-sdk"})
                assert withdrawn.value.code == "TOOL_UNAVAILABLE"
                assert "late-sdk" not in calls
            finally:
                library.close()
    finally:
        await runner.cleanup()
