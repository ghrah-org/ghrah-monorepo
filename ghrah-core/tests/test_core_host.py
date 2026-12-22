"""核对受管 Skill 入口的权限、精确绑定、热更新及原调用恢复。"""

import json
from contextlib import closing
from dataclasses import asdict

import pytest
from ghrah.builtin_abilities import core_tools
from ghrah.builtin_abilities.core_host import BRANCH_INFO, CORE_PRINCIPAL, CoreHost
from ghrah.legacy.ability.execution.trust import ExecutablePin, ScriptPin
from ghrah.legacy.ability.package.definition import parse_definition
from ghrah.legacy.ability.package.library import AbilityLibrary
from ghrah.legacy.ability.package.sources import BUILTIN_ROOT
from ghrah.legacy.ability.system_entries import (
    EXECUTE_TOOL,
    LOAD_SKILL,
    SKILL_ENTRIES,
    SKILL_LOAD,
    SKILL_RUN,
    SKILL_SEARCH,
    generic_target,
)
from ghrah.legacy.agents.entity.directory import AgentTemplate
from ghrah.legacy.agents.entity.model_usage import MeteredReply
from ghrah.legacy.agents.entity.turn_state import ToolCall, ToolResult
from ghrah.legacy.agents.service.managed_tools import ManagedToolLedger
from ghrah.legacy.agents.service.turn_signal import TurnSignal
from ghrah.legacy.core import open_core
from ghrah.legacy.errors import CoreError
from test_execution_recovery import PowerLossError, _stop
from test_execution_sources import SKILL, Model, _claim
from test_execution_sources import installed as installed


def _load(key, path=None):
    return ToolCall(key, "load_skill", {"ref": asdict(SKILL), "path": path})


async def test_skill_host_loads_body_assets_and_rejects_generic_execution(tmp_path, installed):
    root, _ = installed
    with (
        open_core(tmp_path / "core.db", templates=(AgentTemplate("worker"),)) as core,
        closing(AbilityLibrary(core, root, core_tools)) as library,
    ):
        registry = core.abilities.registry
        route = registry.resolve(SKILL_LOAD)
        assert isinstance(route.host, CoreHost)
        assert registry.resolve(SKILL_SEARCH) is route
        assert not registry.online(SKILL_RUN)
        for ref in SKILL_ENTRIES:
            assert not generic_target(ref) and not library.state(ref).bindable
        agent, claim = _claim(core, (SKILL, SKILL_LOAD, SKILL_SEARCH, EXECUTE_TOOL))
        with pytest.raises(CoreError, match="系统入口"):
            core.abilities.bind(agent, "read_guide", SKILL_LOAD)
        calls = (
            ToolCall("find", "search_skills", {}),
            _load("body"),
            _load("asset", "assets/example.md"),
            _load("source", "scripts/render.py"),
            ToolCall(
                "indirect",
                "execute_tool",
                {"ref": asdict(SKILL_LOAD), "arguments": {"ref": asdict(SKILL)}},
            ),
        )

        def check(values):
            [item] = values["find"]["items"]
            assert item["in_load_scope"] and item["scripts"] == []
            assert "包内技能正文" in values["body"]["content"]
            assert values["asset"]["content"] == "assets"
            assert values["source"]["error"] == "ACCESS_DENIED"
            assert values["indirect"]["error"] == "ABILITY_DENIED"

        await core.run_claim(claim, Model(calls, check), TurnSignal())
        records = core.usage._db.execute(
            "SELECT binding_id,target_ref FROM managed_tool_calls WHERE call_id='body'"
        ).fetchall()
        assert len(records) == 1 and "ghrah.skill" in records[0][0]
        assert json.loads(records[0][1]) == list(asdict(SKILL).values())


async def test_legacy_and_new_grants_switch_only_at_next_iteration(tmp_path, installed):
    root, _ = installed
    with (
        open_core(tmp_path / "core.db", templates=(AgentTemplate("worker"),)) as core,
        closing(AbilityLibrary(core, root, core_tools)),
    ):
        agent, claim = _claim(core, (SKILL, LOAD_SKILL, SKILL_LOAD))
        seen = []

        class Switch:
            managed_tool_calls = supports_tool_calls = supports_conversation = True

            async def step_for_turn(self, inputs, tools, call_id):
                assert [item.name for item in tools] == ["load_skill"]
                results = {
                    item.call_id: item.value for item in inputs if isinstance(item, ToolResult)
                }
                seen.append(results)
                if len(seen) == 1:
                    core.abilities.revoke(agent, LOAD_SKILL)
                    call = _load("original")
                elif len(seen) == 2:
                    assert results["original"] == {"error": "ABILITY_DENIED"}
                    call = _load("new")
                else:
                    assert "包内技能正文" in results["new"]["content"]
                    return "完成"
                return MeteredReply(call_id, "fixture", "model", None, None, None, (call,))

        assert (await core.run_claim(claim, Switch(), TurnSignal())).reply.text == "完成"
        bindings = dict(core.usage._db.execute("SELECT call_id,binding_id FROM managed_tool_calls"))
        assert bindings == {
            "original": "system-load_skill-0.2.0",
            "new": "system-ghrah.skill-load_skill-0.1.0",
        }


async def test_withdrawn_host_cannot_be_revived_by_rescan_or_sdk(tmp_path, installed):
    root, digest = installed
    pins = frozenset({ScriptPin(ExecutablePin(SKILL, digest), "render")})
    with (
        open_core(tmp_path / "core.db", templates=(AgentTemplate("worker"),)) as core,
        closing(AbilityLibrary(core, root, core_tools, scripts=pins)) as library,
    ):
        registry = core.abilities.registry
        agent, claim = _claim(core, (BRANCH_INFO, SKILL, SKILL_LOAD))
        instance = registry.admitted(CORE_PRINCIPAL)
        route = registry.resolve(SKILL_LOAD)
        assert registry.online(SKILL_RUN)
        (root / "example/report/1.0.0/skills/report-guide/scripts/render.py").write_text(
            "print('{}')"
        )
        assert library.reload()
        assert not registry.online(SKILL_RUN)
        assert registry.resolve(SKILL_LOAD) is route
        assert registry.withdraw(instance)
        assert not library.reload()
        assert not core.abilities.trusted_managed(SKILL_LOAD)
        assert not core.abilities.executable(BRANCH_INFO)
        with pytest.raises(CoreError, match="可执行实现未装配"):
            await core.abilities.execute_granted(claim.run, BRANCH_INFO, {})


async def test_reopen_adopts_stored_skill_receipt_without_reinvoking(
    tmp_path, installed, monkeypatch
):
    root, _ = installed
    db = tmp_path / "core.db"
    calls = []
    invoke = CoreHost.invoke

    async def tracked(self, call):
        calls.append((call.ref, call.tool_call_id))
        return await invoke(self, call)

    monkeypatch.setattr(CoreHost, "invoke", tracked)

    def check(values):
        assert "包内技能正文" in values["body"]["content"]

    model = Model((_load("body"),), check)
    with (
        open_core(db, templates=(AgentTemplate("worker"),)) as core,
        closing(AbilityLibrary(core, root, core_tools)),
        monkeypatch.context() as patch,
    ):
        agent, claim = _claim(core, (SKILL, SKILL_LOAD))
        patch.setattr(ManagedToolLedger, "adopt", _stop)
        with pytest.raises(PowerLossError):
            await core.run_claim(claim, model, TurnSignal())
    with open_core(db) as core, closing(AbilityLibrary(core, root, core_tools)):
        run = core.agents.attach_run(agent, "restart")
        assert (await core.run_next(run, model)).reply.text == "完成"
        assert calls == [(SKILL_LOAD, "body")]


def test_v2_exposure_requires_boolean():
    raw = (BUILTIN_ROOT / "skill/ability.yaml").read_text()

    def definition(value):
        return parse_definition(
            raw.replace(
                "    title: Search Skills", f"    expose: {value}\n    title: Search Skills"
            ),
            source="test",
        )

    assert not definition("false").operations["search_skills"].expose
    with pytest.raises(ValueError, match="expose"):
        definition('"false"')


@pytest.mark.parametrize("withdraw", [True, False])
async def test_script_lost_receipt_is_not_a_clean_failure(
    tmp_path, installed, monkeypatch, withdraw
):
    root, digest = installed
    pins = frozenset({ScriptPin(ExecutablePin(SKILL, digest), "render")})
    with (
        open_core(tmp_path / "core.db", templates=(AgentTemplate("worker"),)) as core,
        closing(AbilityLibrary(core, root, core_tools, scripts=pins)),
    ):
        registry = core.abilities.registry
        _, claim = _claim(core, (SKILL, SKILL_RUN))
        calls = []

        async def lost(self, call):
            calls.append(call.tool_call_id)
            if withdraw:
                registry.withdraw(registry.admitted(CORE_PRINCIPAL))
                return {"value": "late"}
            raise TimeoutError

        monkeypatch.setattr(CoreHost, "invoke", lost)
        call = ToolCall(
            "script", "run_script", {"ref": asdict(SKILL), "script": "render", "arguments": {}}
        )

        def check(values):
            error = "TOOL_EFFECT_UNKNOWN" if withdraw else "TOOL_TIMEOUT"
            assert values == {"script": {"error": error, "effect": "unknown"}}

        assert (
            await core.run_claim(claim, Model((call,), check), TurnSignal())
        ).reply.text == "完成"
        assert calls == ["script"]
