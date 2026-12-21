import asyncio
import json
import os
import sqlite3
from contextlib import closing
from dataclasses import asdict
from pathlib import Path
from runpy import run_path

import pytest
from ghrah.builtin_abilities import core_tools
from ghrah.legacy.ability.execution import skill_process
from ghrah.legacy.ability.execution.invocation import HostInvocation
from ghrah.legacy.ability.execution.trust import (
    ExecutablePin,
    ScriptPin,
)
from ghrah.legacy.ability.package.library import AbilityLibrary
from ghrah.legacy.ability.package.lock import read_lock
from ghrah.legacy.ability.records import ToolRef
from ghrah.legacy.ability.system_entries import (
    EXECUTE_TOOL,
    RUN_SCRIPT,
    SEARCH_SKILLS,
)
from ghrah.legacy.agents.entity.directory import AgentTemplate
from ghrah.legacy.agents.entity.managed_effects import ManagedCallAddress
from ghrah.legacy.agents.entity.model_usage import MeteredReply
from ghrah.legacy.agents.entity.turn_state import (
    ToolCall,
    ToolResult,
)
from ghrah.legacy.agents.service.turn_signal import TurnSignal
from ghrah.legacy.chat.actor import Message
from ghrah.legacy.communication.records import BranchTarget
from ghrah.legacy.communication.submission import Submission
from ghrah.legacy.core import open_core
from ghrah.legacy.errors import CoreError

CONVERSATION = ToolRef("ghrah.core", "0.1.0", "conversation")
LOCAL = ToolRef("example.report", "1.0.0", "render")
SKILL = ToolRef(LOCAL.package, LOCAL.version, "report-guide")


@pytest.fixture
def installed(tmp_path):
    root = tmp_path / "installed"
    fixture = run_path(str(Path(__file__).parent / "fixtures/install_ability.py"))[
        "install_fixture"
    ]
    path = fixture(root, LOCAL.version, with_scripts=True)
    return root, read_lock(path.parent / "1.0.0.lock.yaml").package_digest


class Model:
    managed_tool_calls = supports_tool_calls = supports_conversation = True

    def __init__(self, calls, check):
        self.calls, self.check = calls, check

    async def step_for_turn(self, inputs, tools, call_id):
        if isinstance(inputs[-1], Message):
            names = {tool.name for tool in tools}
            assert all(call.name in names for call in self.calls)
            return MeteredReply(call_id, "fixture", "model", None, None, None, self.calls)
        self.check({item.call_id: item.value for item in inputs if isinstance(item, ToolResult)})
        return "完成"


def _claim(core, grants, name="执行验证"):
    agent = core.agents.create(name, "worker").agent_id
    for ref in (CONVERSATION, *grants):
        core.abilities.grant(agent, ref)
    session, _ = core.contexts.create_branch(agent, "工具验证", "create")
    target = BranchTarget(agent, session["branch_id"])
    run = core.agents.attach_run(agent, f"fixture-{agent}")
    core.messages.accept_external(
        "viewer", target, Submission(f"execute-{agent}", "执行已授权工具")
    )
    return agent, core.claim_next(run, 1)


async def test_installed_python_needs_deployment_pin_and_receives_model_call_id(
    tmp_path, installed
):
    root, digest = installed
    db = tmp_path / "core.sqlite3"
    with open_core(db, templates=(AgentTemplate("worker"),)) as core:
        with closing(AbilityLibrary(core, root, core_tools)):
            assert not core.abilities.managed_declarable(LOCAL)
            assert not core.abilities.executable(LOCAL)
            with pytest.raises(CoreError) as missing:
                _claim(core, (LOCAL,))
            assert missing.value.code == "BOUND_MEMBER_MISSING"
            assert "example.report@1.0.0/example.report.render（可执行实现未装配）" in str(
                missing.value
            )
        with closing(
            AbilityLibrary(
                core, root, core_tools, python_readonly=frozenset({ExecutablePin(LOCAL, digest)})
            )
        ):
            assert core.abilities.trusted_managed(LOCAL)
            _, claim = _claim(core, (EXECUTE_TOOL, LOCAL), "受管执行")
            call = ToolCall(
                "original-model-call",
                EXECUTE_TOOL.member,
                {
                    "ref": asdict(LOCAL),
                    "arguments": {"text": "call-id"},
                },
            )

            def check(values):
                assert values == {"original-model-call": {"text": "original-model-call"}}

            result = await core.run_claim(claim, Model((call,), check), TurnSignal())
            assert result.reply.text == "完成"


async def test_script_without_host_is_rejected_before_claim(tmp_path, installed):
    root, _ = installed
    with (
        open_core(tmp_path / "core.sqlite3", templates=(AgentTemplate("worker"),)) as core,
        closing(AbilityLibrary(core, root, core_tools, scripts=frozenset())),
    ):
        assert not core.abilities.executor_registered(RUN_SCRIPT)
        with pytest.raises(CoreError) as missing:
            _claim(core, (SKILL, RUN_SCRIPT, SEARCH_SKILLS))
        assert missing.value.code == "BOUND_MEMBER_MISSING"
        assert str(missing.value) == f"绑定的能力成员缺失：{RUN_SCRIPT}（可执行实现未装配）"


@pytest.mark.parametrize("change", ["success", "revoke-entry", "revoke-skill", "scope"])
@pytest.mark.skipif(os.name != "posix", reason="Skill 脚本宿主仅在 POSIX 装配")
async def test_script_permissions_and_original_ledger(tmp_path, installed, monkeypatch, change):
    root, digest = installed
    db = tmp_path / "core.sqlite3"
    monkeypatch.setenv("GHRAH_TEST_SECRET", "must stay in parent")
    pins = frozenset({ScriptPin(ExecutablePin(SKILL, digest), "render")})
    with (
        open_core(db, templates=(AgentTemplate("worker"),)) as core,
        closing(AbilityLibrary(core, root, core_tools, scripts=pins)) as library,
    ):
        agent, claim = _claim(core, (SKILL, RUN_SCRIPT, SEARCH_SKILLS))
        assert library.skill(agent, SKILL, "assets/example.md")["content"] == "assets"
        with pytest.raises(CoreError, match="可读技能资源"):
            library.skill(agent, SKILL, "scripts/render.py")
        if change in ("revoke-entry", "revoke-skill"):
            core.abilities.revoke(agent, RUN_SCRIPT if change == "revoke-entry" else SKILL)
        key = "other" if change == "scope" else "render"
        calls = (
            ToolCall("search", SEARCH_SKILLS.member, {"query": "report-guide"}),
            ToolCall(
                "script",
                RUN_SCRIPT.member,
                {
                    "ref": asdict(SKILL),
                    "script": key,
                    "arguments": {"value": "from-parent"},
                },
            ),
        )

        def check(values):
            if change == "success":
                [skill] = values["search"]["items"]
                assert skill["scripts"] == ["render"]
                assert values["script"] == {"result": "from-parent", "secret": False}
            else:
                assert values["script"] == {"error": "ABILITY_DENIED"}

        result = await core.run_claim(claim, Model(calls, check), TurnSignal())
        assert result.reply.text == "完成"

    if change == "success":
        with closing(sqlite3.connect(db)) as reader:
            call_id, target, state, value = reader.execute(
                "SELECT call_id, target_ref, state, result FROM managed_tool_calls "
                "WHERE turn_id = ? AND tool_name = ?",
                (claim.turn.turn_id, RUN_SCRIPT.member),
            ).fetchone()
        assert call_id == "script" and ToolRef(*json.loads(target)) == SKILL
        assert state == "returned" and json.loads(value) == {
            "result": "from-parent",
            "secret": False,
        }


@pytest.mark.skipif(os.name != "posix", reason="Skill 脚本宿主仅在 POSIX 装配")
@pytest.mark.parametrize(
    ("script", "error"), [("slow", "TOOL_TIMEOUT"), ("large", "TOOL_PAYLOAD_TOO_LARGE")]
)
async def test_script_process_timeout_and_output_limit(
    tmp_path, installed, monkeypatch, script, error
):
    root, digest = installed
    monkeypatch.setattr(skill_process, "_TIMEOUT_SECONDS", 0.5)
    with (
        open_core(tmp_path / "core.sqlite3", templates=(AgentTemplate("worker"),)) as core,
        closing(
            AbilityLibrary(
                core,
                root,
                core_tools,
                scripts=frozenset({ScriptPin(ExecutablePin(SKILL, digest), script)}),
            )
        ),
    ):
        _, claim = _claim(core, (SKILL, RUN_SCRIPT))
        call = ToolCall(
            "script",
            RUN_SCRIPT.member,
            {
                "ref": asdict(SKILL),
                "script": script,
                "arguments": {},
            },
        )

        def check(values):
            assert values == {"script": {"error": error, "effect": "unknown"}}

        assert (
            await core.run_claim(claim, Model((call,), check), TurnSignal())
        ).reply.text == "完成"


@pytest.mark.skipif(os.name != "posix", reason="Skill 脚本宿主仅在 POSIX 装配")
async def test_cancellation_reaps_skill_process(monkeypatch):
    started = asyncio.get_running_loop().create_future()
    spawn = asyncio.create_subprocess_exec

    async def tracked(*args, **kwargs):
        child = await spawn(*args, **kwargs)
        started.set_result(child)
        return child

    monkeypatch.setattr(skill_process.asyncio, "create_subprocess_exec", tracked)
    address = ManagedCallAddress(
        "agent", "instance", None, "branch", "delivery", "turn", 1, 1, 0, "binding"
    )
    invocation = HostInvocation("script", address, lambda: None)
    task = asyncio.create_task(
        skill_process.run_script_process(b"import time\ntime.sleep(30)", {}, invocation)
    )
    child = await asyncio.wait_for(started, 2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, 2)
    assert child.returncode is not None
