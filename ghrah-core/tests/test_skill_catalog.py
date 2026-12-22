from contextlib import closing
from dataclasses import asdict
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from ghrah.builtin_abilities import core_tools
from ghrah.legacy.ability.package.library import AbilityLibrary
from ghrah.legacy.ability.records import ToolRef
from ghrah.legacy.ability.system_entries import (
    DISCOVERY_ENTRIES,
    LOAD_SKILL,
    SEARCH_SKILLS,
)
from ghrah.legacy.agents.entity.directory import AgentTemplate
from ghrah.legacy.agents.entity.model_usage import MeteredReply
from ghrah.legacy.agents.entity.turn_contracts import ModelInputBudget
from ghrah.legacy.agents.entity.turn_state import (
    ExecutionCheckpoint,
    ToolCall,
    ToolResult,
)
from ghrah.legacy.agents.service.skill_catalog import with_skill_reminder
from ghrah.legacy.agents.service.turn_budget import TurnBudget
from ghrah.legacy.agents.service.turn_signal import TurnSignal
from ghrah.legacy.chat.actor import Message
from ghrah.legacy.chat.content import ContentBlock
from ghrah.legacy.communication.records import BranchTarget
from ghrah.legacy.communication.submission import Submission
from ghrah.legacy.core import open_core
from test_component_tools import DIALOGUE

SKILL = ToolRef("ghrah.ability-builder", "0.1.1", "ability-package-development-guide")


def test_skill_reminder_only_changes_latest_user_in_request_view():
    reminder = "<system-reminder><available_skills>技能</available_skills></system-reminder>"
    blocks = (ContentBlock("text", "新问题"), ContentBlock("image", "a" * 32))
    older = Message("user", "旧问题")
    latest = Message("user", "新问题", blocks=blocks, room=("project", "room"))
    call = ToolCall("call-1", "lookup", {})
    result = ToolResult("call-1", {"ok": True})
    original = (
        Message("system", "提示"),
        older,
        Message("assistant", "旧回答"),
        latest,
        call,
        result,
    )

    rendered = with_skill_reminder(original, reminder)

    assert rendered[:3] == original[:3]
    assert rendered[3] == Message(
        "user", f"新问题\n\n{reminder}", blocks=blocks, room=("project", "room")
    )
    assert rendered[4:] == original[4:]
    assert original[3] == latest
    assert with_skill_reminder(original, None) is original
    assert with_skill_reminder(original, "") is original
    assert with_skill_reminder((Message("user", "单条"),), reminder) == (
        Message("user", f"单条\n\n{reminder}"),
    )
    assert with_skill_reminder((Message("user", ""),), reminder) == (Message("user", reminder),)
    with pytest.raises(ValueError, match="缺少可注入的用户消息"):
        with_skill_reminder((Message("assistant", "无用户消息"),), reminder)


async def test_bound_skill_catalog_is_ephemeral_and_loads_body_on_demand(tmp_path):
    with (
        open_core(tmp_path / "core.db", templates=(AgentTemplate("worker"),)) as core,
        closing(AbilityLibrary(core, None, core_tools)),
    ):
        agent = core.agents.create("Agent", "worker").agent_id
        for ref in (*DISCOVERY_ENTRIES, DIALOGUE, SKILL):
            core.abilities.grant(agent, ref)
        session = core.contexts.create_branch(agent, "技能目录", "create")[0]["branch_id"]
        target = BranchTarget(agent, session)
        scope = agent, target.branch_id
        base = core.contexts.configuration(*scope)
        core.contexts.configure(
            *scope, base["head_node_id"], {**base["configuration"], "tool_mode": "override"}, "set"
        )
        run = core.agents.attach_run(agent, "worker")
        requests = []

        class Model:
            managed_tool_calls = supports_tool_calls = supports_conversation = True

            async def step_for_turn(self, inputs, tools, call_id):
                reminders = [
                    item
                    for item in inputs
                    if isinstance(item, Message) and "<available_skills>" in item.text
                ]
                requests.append((inputs, reminders))
                assert {tool.ref for tool in tools} == set(DISCOVERY_ENTRIES)
                if len(requests) == 1:
                    assert isinstance(inputs[-1], Message) and len(reminders) == 1
                    assert inputs[-1].text.startswith(
                        "列出技能\n\n<system-reminder>\n<available_skills>"
                    )
                    catalog = inputs[-1].text.removeprefix("列出技能\n\n")
                    assert catalog.startswith("<system-reminder>\n<available_skills>")
                    assert "- name: ability-package-development-guide" in catalog
                    assert "  description: 定义一个 Ability 包的标准结构" in catalog
                    assert (
                        "  path: ghrah/ability-builder/skills/"
                        "ability-package-development-guide/SKILL.md" in catalog
                    )
                    assert "ref:" not in catalog and "{" not in catalog
                    assert "load_skill" in catalog
                    assert "# Ability 包开发指南" not in catalog
                    assert "## 术语" not in catalog
                    assert "<bound_skills>" not in catalog and "<skill " not in catalog
                    assert len(catalog) < 600
                    call = ToolCall("load-1", LOAD_SKILL.member, {"ref": asdict(SKILL)})
                    return MeteredReply(call_id, "test", "model", None, None, None, (call,))
                if len(requests) == 2:
                    assert isinstance(inputs[-1], ToolResult)
                    loaded = inputs[-1].value
                    assert isinstance(loaded, dict) and "# Ability 包开发指南" in loaded["content"]
                    assert len(reminders) == 1
                    assert reminders[0].text.startswith("列出技能\n\n<system-reminder>")
                    assert core.abilities.revoke(agent, SKILL)
                    call = ToolCall("search-2", SEARCH_SKILLS.member, {"query": "Ability"})
                    return MeteredReply(call_id, "test", "model", None, None, None, (call,))
                assert isinstance(inputs[-1], ToolResult)
                assert reminders == []
                assert inputs[0] == Message("user", "列出技能")
                return "目录已刷新"

        turn = core.messages.accept_external(
            "viewer", target, Submission("request", "列出技能")
        ).turn
        claim = core.claim_next(run, 1)
        assert claim.turn.turn_id == turn.turn_id
        finished = await core.run_claim(claim, Model(), TurnSignal())
        assert finished.reply is not None, (
            finished.delivery.error,
            getattr(finished.delivery, "diagnostic", None),
        )
        assert finished.reply.text == "目录已刷新"
        assert len(requests) == 3
        assert not any(
            isinstance(item, Message) and "<available_skills>" in item.text
            for item in requests[-1][0]
        )


async def test_catalog_is_injected_without_tools_and_missing_summary_fails_explicitly(
    tmp_path, monkeypatch
):
    with (
        open_core(tmp_path / "core.db", templates=(AgentTemplate("worker"),)) as core,
        closing(AbilityLibrary(core, None, core_tools)),
    ):
        agent = core.agents.create("Agent", "worker").agent_id
        core.abilities.grant(agent, SKILL)
        core.abilities.grant(agent, DIALOGUE)
        session = core.contexts.create_branch(agent, "直接技能", "create")[0]["branch_id"]
        target = BranchTarget(agent, session)
        run = core.agents.attach_run(agent, "worker")
        requests = []

        class Model:
            managed_tool_calls = supports_tool_calls = supports_conversation = True

            async def step_for_turn(self, inputs, tools, call_id):
                requests.append((inputs, tools))
                assert tools == ()
                assert inputs[-1].text.startswith("遵循技能\n\n<system-reminder>")
                assert "<available_skills>" in inputs[-1].text
                assert "# Ability 包开发指南" not in inputs[-1].text
                return "已读取目录"

        core.messages.accept_external("viewer", target, Submission("request", "遵循技能"))
        finished = await core.run_claim(core.claim_next(run, 1), Model(), TurnSignal())
        assert finished.reply is not None, finished.delivery.error
        assert finished.reply.text == "已读取目录"
        assert len(requests) == 1
        original = core.abilities.catalog.tool_spec
        monkeypatch.setattr(
            core.abilities.catalog,
            "tool_spec",
            lambda ref: None if ref == SKILL else original(ref),
        )
        core.messages.accept_external("viewer", target, Submission("request-2", "再次请求"))
        broken = await core.run_claim(core.claim_next(run, 1), Model(), TurnSignal())
        assert broken.delivery.error == "BOUND_MEMBER_MISSING"
        assert len(requests) == 1


async def test_transient_reminder_is_measured_with_the_model_request_only():
    class Model:
        def __init__(self):
            self.measured = []

        def measure_input(self, inputs, tools, call_id):
            self.measured.append(inputs)
            return ModelInputBudget(encoded_bytes=len(inputs), ipc_limit_bytes=1024)

    messages = Mock()
    messages.require_claim.return_value.delivery.pause_mode = None
    service = TurnBudget(messages, Mock(), Mock())
    claim = Mock()
    claim.configuration.configuration.model_options.compaction_threshold = 85
    state = ExecutionCheckpoint([Message("user", "查询")])
    model = Model()
    reminder = "<system-reminder><available_skills>技能</available_skills></system-reminder>"
    await service.prepare(
        SimpleNamespace(claim=claim, state=state),
        model,
        TurnSignal(),
        (),
        "first",
        managed=True,
        reminder=reminder,
    )
    assert model.measured == [(Message("user", f"查询\n\n{reminder}"),)]
    assert state.inputs == [Message("user", "查询")]
