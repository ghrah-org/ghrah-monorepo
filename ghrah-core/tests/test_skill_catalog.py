import json
from contextlib import closing
from dataclasses import asdict
from html import escape
from types import SimpleNamespace
from unittest.mock import Mock

from ghrah.builtin_abilities import core_tools
from ghrah.legacy.ability.package.library import AbilityLibrary
from ghrah.legacy.ability.records import ToolRef
from ghrah.legacy.ability.system_entries import DISCOVERY_ENTRIES, SEARCH_SKILLS
from ghrah.legacy.agents.entity.directory import AgentTemplate
from ghrah.legacy.agents.entity.model_options import ModelOptions
from ghrah.legacy.agents.entity.model_usage import MeteredReply
from ghrah.legacy.agents.entity.turn_contracts import ModelInputBudget
from ghrah.legacy.agents.entity.turn_state import ExecutionCheckpoint, ToolCall, ToolResult
from ghrah.legacy.agents.service.turn_budget import TurnBudget
from ghrah.legacy.agents.service.turn_signal import TurnSignal
from ghrah.legacy.chat.actor import Message
from ghrah.legacy.communication.records import BranchTarget
from ghrah.legacy.communication.submission import Submission
from ghrah.legacy.core import open_core
from test_component_tools import DIALOGUE

SKILL = ToolRef("ghrah.ability-builder", "0.1.1", "ability-package-development-guide")


async def test_bound_skill_body_is_ephemeral_and_rebuilt_from_live_grants(tmp_path):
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
                    if isinstance(item, Message) and "<bound_skills>" in item.text
                ]
                requests.append((inputs, reminders))
                assert {tool.ref for tool in tools} == set(DISCOVERY_ENTRIES)
                if len(requests) == 1:
                    assert isinstance(inputs[-1], Message) and len(reminders) == 1
                    encoded = json.dumps(asdict(SKILL), separators=(",", ":"))
                    assert f'ref="{escape(encoded)}"' in reminders[0].text
                    assert len(reminders[0].text) > 500
                    call = ToolCall("search-1", SEARCH_SKILLS.member, {"query": "Ability"})
                    return MeteredReply(call_id, "test", "model", None, None, None, (call,))
                if len(requests) == 2:
                    assert isinstance(inputs[-2], ToolResult)
                    assert isinstance(inputs[-1], Message) and len(reminders) == 1
                    assert core.abilities.revoke(agent, SKILL)
                    call = ToolCall("search-2", SEARCH_SKILLS.member, {"query": "Ability"})
                    return MeteredReply(call_id, "test", "model", None, None, None, (call,))
                assert isinstance(inputs[-1], ToolResult)
                assert reminders == []
                return "目录已刷新"

        core.messages.accept_external("viewer", target, Submission("request", "列出技能"))
        claim = core.claim_next(run, 1)
        assert claim is not None
        finished = await core.run_claim(claim, Model(), TurnSignal())
        assert finished.reply is not None, finished.delivery.error
        assert finished.reply.text == "目录已刷新"
        assert len(requests) == 3
        assert not any(
            isinstance(item, Message) and "<bound_skills>" in item.text for item in requests[-1][0]
        )


async def test_bound_skill_needs_no_load_tool_and_missing_body_fails_explicitly(tmp_path):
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
                assert "<bound_skills>" in inputs[-1].text
                return "已读取正文"

        core.messages.accept_external("viewer", target, Submission("request", "遵循技能"))
        finished = await core.run_claim(core.claim_next(run, 1), Model(), TurnSignal())
        assert finished.reply is not None, finished.delivery.error
        assert finished.reply.text == "已读取正文"
        assert len(requests) == 1
        core.abilities._skill_documents.pop(SKILL)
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

    claim.configuration.configuration.model_options = ModelOptions(compaction_threshold=85)
    state = ExecutionCheckpoint([Message("user", "查询")])
    model = Model()
    reminder = Message(
        "user", "<system-reminder><available_skills>技能</available_skills></system-reminder>"
    )
    await service.prepare(
        SimpleNamespace(claim=claim, state=state),
        model,
        TurnSignal(),
        (),
        "first",
        managed=True,
        reminder=reminder,
    )
    assert model.measured == [(Message("user", "查询"), reminder)]
    assert state.inputs == [Message("user", "查询")]


async def test_skill_snapshot_survives_retry_and_history(tmp_path):
    with (
        open_core(tmp_path / "core.db", templates=(AgentTemplate("worker"),)) as core,
        closing(AbilityLibrary(core, None, core_tools)),
    ):
        agent = core.agents.create("Agent", "worker").agent_id
        for ref in (DIALOGUE, SKILL):
            core.abilities.grant(agent, ref)
        target = core.messages.default_target(agent)
        run = core.agents.attach_run(agent, "worker")
        sent = []

        class Model:
            managed_tool_calls = supports_conversation = supports_tool_calls = True

            async def step_for_turn(self, inputs, tools, call_id):
                sent.append(tuple(inputs))
                if len(sent) == 1:
                    assert core.abilities.revoke(agent, SKILL)
                    raise ConnectionError
                return "完成"

        core.messages.accept_external("viewer", target, Submission("start", "开始"))
        result = await core.run_claim(core.claim_next(run, 1), Model(), TurnSignal())
        assert result.reply is not None, result.delivery.error
        assert len(sent) == 2 and sent[0] == sent[1]
        assert "<bound_skills>" in sent[0][-1].text
        item = core.history.iteration(**asdict(target), turn_id=result.turn_id, iteration=0)
        assert len(item["attempts"]) == 2
        assert item["inputs"][-1]["text"] == sent[0][-1].text
