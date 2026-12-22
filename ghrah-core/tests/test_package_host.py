"""已安装混合包在 Core 进程内的真实调用、授权与版本撤回。"""

import json
import os
import sqlite3
import sys
from contextlib import closing
from dataclasses import asdict, replace
from pathlib import Path
from runpy import run_path

import pytest
from ghrah.builtin_abilities import core_tools
from ghrah.builtin_abilities.core_host import BRANCH_INFO
from ghrah.legacy.ability.execution.trust import ExecutablePin, ScriptPin
from ghrah.legacy.ability.package.host import PackageHost
from ghrah.legacy.ability.package.library import AbilityLibrary
from ghrah.legacy.ability.package.lock import read_lock
from ghrah.legacy.ability.records import ToolRef
from ghrah.legacy.ability.system_entries import EXECUTE_TOOL, SKILL_LOAD, SKILL_RUN, SKILL_SEARCH
from ghrah.legacy.agents.entity.directory import AgentTemplate
from ghrah.legacy.agents.entity.managed_effects import ManagedCallAddress
from ghrah.legacy.agents.entity.turn_state import ToolCall
from ghrah.legacy.agents.service.turn_signal import TurnSignal
from ghrah.legacy.communication.submission import Submission
from ghrah.legacy.core import open_core
from ghrah.legacy.errors import CoreError
from ghrah.legacy.mcp.runtime import Endpoint, McpTools
from test_execution_sources import CONVERSATION, LOCAL, SKILL, Model, _claim


def _install(root, ref):
    fixture = run_path(str(Path(__file__).parent / "fixtures/install_ability.py"))
    path = fixture["install_fixture"](root, ref.version, with_scripts=True)
    digest = read_lock(path.parent / f"{ref.version}.lock.yaml").package_digest
    return ExecutablePin(ref, digest)


@pytest.mark.parametrize("forwarded", [False, True], ids=["bound", "on-demand"])
async def test_package_routes_original_model_call(tmp_path, forwarded):
    root = tmp_path / "installed"
    pin = _install(root, LOCAL)
    await _check_model_call(tmp_path, forwarded, pin)


async def _check_model_call(tmp_path, forwarded, pin):
    root = tmp_path / "installed"
    db = tmp_path / "core.db"
    with (
        open_core(db, templates=(AgentTemplate("worker"),)) as core,
        closing(
            AbilityLibrary(core, root, core_tools, python_readonly=frozenset({pin}))
        ) as library,
    ):
        access = core.abilities
        route = access.registry.resolve(LOCAL)
        assert isinstance(route.host, PackageHost)
        assert route.host.describe().refs == (LOCAL,)
        assert access.registry.resolve(BRANCH_INFO).instance != route.instance
        assert not library.reload()
        assert access.registry.resolve(LOCAL) is route
        agent = core.agents.create("报表", "worker").agent_id
        run = core.agents.attach_run(agent, "worker-1")
        for ref in (CONVERSATION, LOCAL, SKILL):
            access.grant(agent, ref)
        args = {"text": "call-id"}
        if forwarded:
            access.grant(agent, EXECUTE_TOOL)
            call = ToolCall(
                "forward-id", EXECUTE_TOOL.member, {"ref": asdict(LOCAL), "arguments": args}
            )
        else:
            access.bind(agent, "render", LOCAL)
            call = ToolCall("direct-id", "render", args)
        core.messages.accept_external(
            "viewer", core.messages.default_target(agent), Submission("test", "报表")
        )
        claim = core.claim_next(run, 1)
        if not forwarded:
            address = ManagedCallAddress.claimed(claim, 1, 0, "binding")
            with pytest.raises(CoreError) as missing:
                await access.registry.execute(
                    LOCAL, address, args, approval=None, authorize=lambda: None
                )
            assert missing.value.code == "ABILITY_DENIED"
        expected = {"text": call.call_id}
        runtime_args = {"text": "runtime"}
        if forwarded:
            runtime_args = {"ref": asdict(LOCAL), "arguments": runtime_args}
        probe = ToolCall("probe", call.name, runtime_args)
        identity = {"text": f"{os.getpid()}:{id(sys)}"}

        def check(values):
            assert values == {call.call_id: expected, "probe": identity}

        result = await core.run_claim(claim, Model((call, probe), check), TurnSignal())
        assert result.reply is not None, result.delivery.error
        assert result.reply.text == "完成"
        with closing(sqlite3.connect(db)) as con:
            rows = con.execute(
                "SELECT call_id,result FROM managed_tool_calls WHERE turn_id=?",
                (claim.turn.turn_id,),
            ).fetchall()
        assert len(rows) == 2
        assert {key: json.loads(value) for key, value in rows} == {
            call.call_id: expected,
            "probe": identity,
        }
        assert access.registry.withdraw(route.instance)
        library.reload()
        assert not access.trusted_managed(LOCAL)
        with pytest.raises(CoreError) as exc:
            await access.execute_granted(run, LOCAL, args)
        assert exc.value.code == "BOUND_MEMBER_MISSING"
        assert "包内技能正文" in library.skill(agent, SKILL)["content"]
        assert not access.registry.declares(SKILL)


async def test_package_version_isolation_and_reload(tmp_path):
    root = tmp_path / "installed"
    other = replace(LOCAL, version="1.1.0")
    pins = frozenset(_install(root, ref) for ref in (LOCAL, other))
    with open_core(tmp_path / "db", templates=(AgentTemplate("worker"),)) as core:
        registry = core.abilities.registry

        def loaded():
            return any(
                name.startswith("_ghrah_ability_")
                and str(root) in str(getattr(module, "__file__", ""))
                for name, module in sys.modules.copy().items()
            )

        with closing(AbilityLibrary(core, root, core_tools)):
            assert not loaded()
            assert not registry.online(LOCAL)
            assert not core.abilities.managed_declarable(LOCAL)
        with closing(AbilityLibrary(core, root, core_tools, python_readonly=pins)) as lib:
            assert not loaded()
            first = registry.resolve(LOCAL)
            second = registry.resolve(other)
            assert first.instance.principal != second.instance.principal
            agent = core.agents.create("版本", "worker").agent_id
            core.abilities.grant(agent, other)
            run = core.agents.attach_run(agent, "instance")
            source = root / "example/report/1.0.0/operations/render.py"
            original = source.read_bytes()
            source.write_bytes(original + b"\n")
            assert lib.reload()
            assert not registry.declares(LOCAL)
            assert registry.resolve(other) is second
            assert await core.abilities.execute_granted(run, other, {"text": "v"}) == {
                "text": "1.1.0v"
            }
            assert loaded()
            source.write_bytes(original)
            assert lib.reload()
            assert registry.resolve(LOCAL).instance.generation > first.instance.generation
            assert not registry.withdraw(first.instance)
            assert registry.online(LOCAL)
        assert not loaded()
        assert not registry.declares(LOCAL) and not registry.declares(other)


def test_mcp_refresh_is_per_version_and_keeps_offline_catalog(tmp_path):
    root = tmp_path / "installed"
    pin = _install(root, LOCAL)
    fixture = run_path(str(Path(__file__).parent / "fixtures/install_ability.py"))
    fixture["install_mcp_fixture"](root)
    ref = ToolRef("mcp.demo", "1.0.0", "render")
    target = Endpoint("http://127.0.0.1:1/mcp")

    def connection(name):
        assert name == "demo"
        if target is None:
            raise CoreError("MCP_UNAVAILABLE", "配置已移除")
        return target

    mcp = McpTools({}, source=connection, readonly={"demo": frozenset({"render_document"})})
    db = tmp_path / "core.db"
    with (
        open_core(db, templates=(AgentTemplate("worker"),)) as core,
        closing(
            AbilityLibrary(
                core,
                root,
                core_tools,
                mcp=mcp,
                python_readonly=frozenset({pin}),
            )
        ) as library,
    ):
        reg = core.abilities.registry
        local = reg.resolve(LOCAL)
        original = reg.resolve(ref)
        assert isinstance(original.host, PackageHost)
        assert target.url not in repr(original.host.revision)
        agent = core.agents.create("用户", "worker").agent_id
        core.abilities.grant(agent, ref)
        assert not library.reload(refresh_connections=True)
        assert reg.resolve(ref) is original
        target = Endpoint("http://127.0.0.1:2/mcp")
        assert library.reload(refresh_connections=True)
        refreshed = reg.resolve(ref)
        assert refreshed.instance.generation > original.instance.generation
        assert not reg.withdraw(original.instance)
        assert reg.resolve(LOCAL) is local
        target = None
        assert library.reload(refresh_connections=True)
        assert not reg.online(ref)
        assert library.member_status(ref, agent) == "operation"
        assert reg.resolve(LOCAL) is local
        assert library.member_status(SKILL) == "skill"
    with (
        open_core(db) as core,
        closing(AbilityLibrary(core, root, core_tools, mcp=mcp)) as offline,
    ):
        assert offline.member_status(ref, agent) == "operation"
        assert not offline.state(ref).executable and offline.state(ref).declarable
        assert not core.abilities.registry.online(ref)
        target = Endpoint("http://127.0.0.1:3/mcp")
        assert offline.reload(refresh_connections=True)
        assert core.abilities.registry.online(ref)
    with (
        open_core(db) as core,
        closing(AbilityLibrary(core, root, core_tools, mcp=McpTools({"demo": target}))) as blocked,
    ):
        assert blocked.member_status(ref, agent) == "operation"
        assert not blocked.state(ref).executable
        assert not core.abilities.registry.online(ref)


async def test_withdraw_package_keeps_independently_authorized_skill_operations(tmp_path):
    root = tmp_path / "installed"
    pin = _install(root, LOCAL)
    scripts = frozenset({ScriptPin(ExecutablePin(SKILL, pin.digest), "render")})
    with (
        open_core(tmp_path / "core.db", templates=(AgentTemplate("worker"),)) as core,
        closing(
            AbilityLibrary(
                core, root, core_tools, python_readonly=frozenset({pin}), scripts=scripts
            )
        ) as library,
    ):
        access = core.abilities
        package = access.registry.resolve(LOCAL)
        core_route = access.registry.resolve(SKILL_LOAD)
        assert core_route.instance != package.instance
        assert access.registry.withdraw(package.instance)
        assert not library.reload()
        assert access.registry.resolve(SKILL_LOAD) is core_route
        assert not access.registry.online(LOCAL)
        _, claim = _claim(core, (LOCAL, EXECUTE_TOOL, SKILL, SKILL_SEARCH, SKILL_LOAD, SKILL_RUN))
        calls = (
            ToolCall(
                "offline", "execute_tool", {"ref": asdict(LOCAL), "arguments": {"text": "no"}}
            ),
            ToolCall("find", "search_skills", {}),
            ToolCall("guide", "load_skill", {"ref": asdict(SKILL)}),
            ToolCall(
                "example", "load_skill", {"ref": asdict(SKILL), "path": "references/example.md"}
            ),
            ToolCall(
                "script",
                "run_script",
                {"ref": asdict(SKILL), "script": "render", "arguments": {"value": "ok"}},
            ),
        )

        def check(values):
            assert values["offline"] == {"error": "TOOL_UNAVAILABLE"}
            [item] = values["find"]["items"]
            assert item["ref"] == asdict(SKILL) and item["scripts"] == ["render"]
            assert "包内技能正文" in values["guide"]["content"]
            assert values["example"]["content"] == "references"
            assert values["script"]["result"] == "ok"

        result = await core.run_claim(claim, Model(calls, check), TurnSignal())
        assert result.reply.text == "完成"


def test_package_restart_keeps_binding_without_broadening_deployment_trust(tmp_path):
    db, root = tmp_path / "db", tmp_path / "installed"
    pin = _install(root, LOCAL)
    wrong = replace(pin, digest="sha256:" + "0" * 64)
    for index, permission in enumerate((pin, wrong, pin)):
        with (
            open_core(db, templates=(AgentTemplate("worker"),)) as core,
            closing(
                AbilityLibrary(core, root, core_tools, python_readonly=frozenset({permission}))
            ),
        ):
            access = core.abilities
            if index == 0:
                agent = core.agents.create("切换", "worker").agent_id
                access.grant(agent, LOCAL)
                tool = access.bind(agent, "report", LOCAL)
            assert access.authorized_tools(agent) == (tool,)
            assert access.registry.online(LOCAL) == (permission == pin)
            assert access.binding_current(agent, tool, managed=True) == (permission == pin)
            assert access.registry.online(BRANCH_INFO)
