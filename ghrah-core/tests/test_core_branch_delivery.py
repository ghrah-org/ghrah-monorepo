from contextlib import closing
from dataclasses import asdict

import pytest
from ghrah.builtin_abilities import core_tools
from ghrah.legacy.ability.package.library import AbilityLibrary
from ghrah.legacy.ability.records import ToolRef
from ghrah.legacy.agents.entity.directory import AgentTemplate
from ghrah.legacy.agents.entity.execution_policy import SlotLimits
from ghrah.legacy.agents.entity.turn_contracts import TextOnlyModel
from ghrah.legacy.agents.entity.turn_state import ExecutionCheckpoint
from ghrah.legacy.agents.service.turn_signal import TurnSignal
from ghrah.legacy.chat.actor import Message
from ghrah.legacy.chat.content import ContentBlock
from ghrah.legacy.communication.records import (
    BranchTarget,
    DeliveryState,
    RoomAddress,
    TurnControlCommand,
)
from ghrah.legacy.communication.submission import Submission
from ghrah.legacy.core import open_core
from ghrah.legacy.errors import CoreError


def test_branch_addresses_are_frozen_and_claimed_serially(tmp_path):
    database = tmp_path / "core.sqlite3"
    request = Submission("to-two-branches", "同一 Agent 的两个收件分支")
    with open_core(database, templates=(AgentTemplate("worker"),)) as core:
        agent = core.agents.create("工作 Agent", "worker").agent_id
        session, _ = core.contexts.create_branch(agent, "执行上下文", "create")
        branch_id = session["branch_id"]
        main = BranchTarget(agent, branch_id)
        base = next(
            branch for branch in core.action_chains.branches(agent) if branch.branch_id == branch_id
        )
        fork, _ = core.contexts.fork(agent, main.branch_id, base.head_node_id, "派生", "fork")
        derived = BranchTarget(agent, fork["branch_id"])
        first = core.messages.accept_external_many("viewer", (derived, main), request)
        queued, runnable = first.turns
        assert first.created and queued.message == runnable.message
        assert queued.delivery.delivery_id != runnable.delivery.delivery_id
        assert queued.delivery.branch_id == derived.branch_id
        assert runnable.delivery.branch_id == main.branch_id

        other = core.agents.create("其他 Agent", "worker").agent_id
        with pytest.raises(CoreError) as foreign:
            core.messages.accept_external_many(
                "viewer", (BranchTarget(other, derived.branch_id),), Submission("foreign", "越权")
            )
        assert foreign.value.code == "BRANCH_NOT_FOUND"
        with pytest.raises(CoreError) as duplicate:
            core.messages.accept_external_many("viewer", (main, main), Submission("double", "重复"))
        assert duplicate.value.code == "INVALID_ARGUMENT"

        run = core.agents.attach_run(agent, "first-run")
        claim = core.messages.claim(run)
        assert claim.turn.turn_id == queued.turn_id
        assert core.messages.claim(run) is None
        settled_fork = core.messages.complete(claim, "派生分支回复")
        claim = core.messages.claim(run)
        assert claim.turn.turn_id == runnable.turn_id
        completed = core.messages.complete(claim, "主分支回复")
        assert completed.reply.sender_branch_id == main.branch_id
        assert completed.reply.sender_turn_id == completed.turn_id
        assert core.messages.claim(run) is None
        assert core.messages.branch_mailbox(derived) == (settled_fork,)
        history = core.action_chains.history(agent, derived.branch_id)
        assert [node.kind for node in history] == [
            "turn_completed",
            "turn_started",
            "configuration_changed",
            "root",
        ]
        assert history[0].branch_id == derived.branch_id

    with open_core(database) as core:
        replay = core.messages.accept_external_many(
            "viewer", (derived, main), request, allow_new=False
        )
        assert not replay.created and replay.turns == (settled_fork, completed)
        with pytest.raises(CoreError) as conflict:
            core.messages.accept_external_many("viewer", (main, derived), request)
        assert conflict.value.code == "IDEMPOTENCY_CONFLICT"
        assert core.messages.branch_mailbox(derived)[0].delivery.state == DeliveryState.COMPLETED


def test_agent_branch_source_is_derived_from_live_turn_and_persisted(tmp_path):
    database = tmp_path / "core.sqlite3"
    with open_core(database, templates=(AgentTemplate("worker"),)) as core:
        source = core.agents.create("发送者", "worker").agent_id
        receiver = core.agents.create("接收者", "worker").agent_id
        recipient = core.messages.default_target(receiver)
        run = core.agents.attach_run(source, "sender")
        core.messages.accept_external(
            "viewer",
            core.messages.default_target(source),
            Submission("work", "派发工作"),
        )
        claim = core.messages.claim(run)
        submission = Submission("delegate", "委派消息")
        sent = core.messages.send_from(claim, (recipient,), submission)
        replay = core.messages.send_from(claim, (recipient,), submission)
        assert sent.created and not replay.created and replay.turns == sent.turns
        (turn,) = sent.turns
        assert turn.message.sender_id == source
        assert turn.message.sender_branch_id == claim.turn.delivery.branch_id
        assert turn.message.sender_turn_id == claim.turn.turn_id
        core.messages.complete(claim, "已派发")
        with pytest.raises(CoreError) as stale:
            core.messages.send_from(claim, (recipient,), Submission("late", "迟到"))
        assert stale.value.code == "STALE_DELIVERY"
    with open_core(database) as core:
        assert core.messages.branch_mailbox(recipient) == (turn,)
        assert core.messages.sent(BranchTarget(source, claim.turn.delivery.branch_id)) == (turn,)


def test_inherited_attachment_retains_original_room_in_shared_branch(tmp_path):
    room = RoomAddress("project", "room")
    with open_core(tmp_path / "core.sqlite3", templates=(AgentTemplate("worker"),)) as core:
        agent = core.agents.create("工作 Agent", "worker").agent_id
        session, _ = core.contexts.create_branch(agent, "执行上下文", "create")
        branch_id = session["branch_id"]
        main = BranchTarget(agent, branch_id)
        run = core.agents.attach_run(agent, "first-run")
        slots = SlotLimits(default=2)
        reference = ContentBlock("file", "a" * 32)
        core.messages.accept_external_many(
            "viewer", (main,), Submission("attachment", "", (reference,)), room=room
        )
        original = core.claim_next(run, slots)
        assert original is not None and original.turn.delivery.exclusive
        core.messages.complete(original, "收到文件")

        base = next(
            branch for branch in core.action_chains.branches(agent) if branch.branch_id == branch_id
        )
        fork, _ = core.contexts.fork(agent, main.branch_id, base.head_node_id, "派生", "fork")
        derived = BranchTarget(agent, fork["branch_id"])
        core.messages.accept_external_many(
            "viewer",
            (main,),
            Submission("other-room", "另外一个 Room"),
            room=RoomAddress("project", "other"),
        )
        core.messages.accept_external_many(
            "viewer", (derived,), Submission("same-room", "继续文件话题"), room=room
        )
        continued = core.claim_next(run, slots)
        assert continued is not None and continued.turn.delivery.exclusive
        assert core.messages.context(continued)[0].blocks == (reference,)
        assert core.messages.context(continued)[0].room == (room.project_id, room.room_id)
        assert core.scheduling_status(run, slots, ()) == (1, "exclusive_running")
        assert core.claim_next(run, slots) is None
        core.messages.complete(continued, "已回复另一个 Room")

        inherits = core.claim_next(run, slots)
        assert inherits is not None and inherits.turn.delivery.exclusive
        assert core.messages.context(inherits)[0].blocks == (reference,)


async def test_bound_tools_force_exclusive_admission_and_reject_unsupported_endpoint(tmp_path):
    ref = ToolRef("ghrah.core", "0.1.0", "branch_info")
    conversation = ToolRef("ghrah.core", "0.1.0", "conversation")
    slots = SlotLimits(default=2)
    with (
        open_core(tmp_path / "core.sqlite3", templates=(AgentTemplate("test"),)) as core,
        closing(AbilityLibrary(core, None, core_tools)),
    ):
        agent = core.agents.create("执行器", "test").agent_id

        def new_branch(name):
            session = core.contexts.create_branch(agent, name, name)[0]["branch_id"]
            return session, BranchTarget(agent, session)

        (branch_a, plain_a), (branch_b, plain_b), (tool_branch, tools) = (
            new_branch(name) for name in ("plain-a", "plain-b", "tools")
        )
        for branch_id, target in ((branch_a, plain_a), (branch_b, plain_b)):
            plain_scope = (agent, target.branch_id)
            before = core.contexts.configuration(*plain_scope)
            core.contexts.configure(
                *plain_scope,
                before["head_node_id"],
                {**before["configuration"], "tool_mode": "text_only"},
                f"plain-{branch_id}",
            )
        for tool in (ref, conversation):
            core.abilities.grant(agent, tool)
        scope = (agent, tools.branch_id)
        initial = core.contexts.configuration(*scope)
        selected, _ = core.contexts.configure(
            *scope,
            initial["head_node_id"],
            {**initial["configuration"], "model_endpoint": "configured-endpoint"},
            "tools-config",
            tool_selection=[{"ref": asdict(ref)}],
        )
        run = core.agents.attach_run(agent, "worker")

        def submit(target, key):
            return core.messages.accept_external("viewer", target, Submission(key, key)).turn

        a, b, guarded, later = (
            submit(target, key)
            for target, key in ((plain_a, "a"), (plain_b, "b"), (tools, "tool"), (plain_b, "later"))
        )
        first = core.claim_next(run, slots)
        assert first.turn.turn_id == a.turn_id and first.turn.delivery.exclusive
        assert first.tool_policy.mode == "text_only"
        assert first.tool_policy.reason == "tool_declarations"
        assert [tool.name for tool in first.tool_policy.managed] == ["branch_info"]
        assert [tool.name for tool in first.tool_policy.legacy] == ["branch_info"]
        assert core.claim_next(run, slots) is None
        assert core.scheduling_status(run, slots, ()) == (1, "exclusive_running")
        core.messages.complete(first, "先完成")

        second = core.claim_next(run, slots)
        assert second.turn.turn_id == b.turn_id and second.turn.delivery.exclusive
        assert second.tool_policy.mode == "text_only"
        assert second.tool_policy.reason == "tool_declarations"
        core.messages.complete(second, "先完成")

        target = core.model_candidate(run, slots, ())
        assert target.turn_id == guarded.turn_id and target.endpoint == "configured-endpoint"
        with pytest.raises(CoreError) as unsupported:
            core.claim_next(run, slots, text_only_model=TextOnlyModel(target, "unrelated"))
        assert unsupported.value.code == "MODEL_CONFIGURATION_UNAVAILABLE"
        assert "不支持工具调用" in str(unsupported.value)
        claim = core.claim_next(run, slots)
        assert claim.turn.turn_id == guarded.turn_id and claim.turn.delivery.exclusive
        assert claim.configuration.source_node_id == selected["source_node_id"]
        assert claim.tool_policy.endpoint == "configured-endpoint"
        assert claim.tool_policy.reason == "tool_declarations"
        assert core.scheduling_status(run, slots, ()) == (1, "exclusive_running")
        assert core.claim_next(run, slots) is None
        core.messages.controls.request(
            agent,
            TurnControlCommand(
                guarded.delivery.branch_id,
                guarded.turn_id,
                guarded.delivery.delivery_id,
                claim.turn.delivery.execution_generation,
                "pause",
                run.instance_id,
            ),
            "hard",
        )
        core.messages.controls.suspend(
            claim,
            core.action_chains.head(claim.turn),
            ExecutionCheckpoint([Message("user", "原输入")]),
        )
        concurrently = core.claim_next(run, slots)
        assert concurrently.turn.turn_id == later.turn_id and concurrently.turn.delivery.exclusive
        assert core.scheduling_status(run, slots, ()) == (1, "branch_head")
        core.abilities.revoke(agent, ref)
        command = TurnControlCommand(
            guarded.delivery.branch_id,
            guarded.turn_id,
            guarded.delivery.delivery_id,
            claim.turn.delivery.execution_generation,
            "resume",
        )
        core.messages.controls.request(agent, command, "resume")
        assert core.model_candidate(run, slots, ()) is None
        assert core.scheduling_status(run, slots, ()) == (1, "exclusive_running")
        assert core.claim_next(run, slots) is None
        core.messages.complete(concurrently, "释放独占槽")
        resumed = core.claim_next(run, slots)
        assert resumed.turn.delivery.exclusive and resumed.turn.delivery.execution_generation == 2
        assert resumed.configuration == claim.configuration
        assert resumed.tool_policy == claim.tool_policy
        core.messages.complete(resumed, "继续完成")

        now_unavailable = submit(tools, "revoked-choice")
        shared_without_grant = core.claim_next(run, slots)
        assert shared_without_grant.turn.turn_id == now_unavailable.turn_id
        assert not shared_without_grant.turn.delivery.exclusive
        assert shared_without_grant.tool_policy.reason == "no_managed_tools"

        core.abilities.grant(agent, ref)
        rebound = core.abilities.bind(agent, "branch_info", ref)
        configuration = core.contexts.configuration(*scope)
        stale_pin = configuration["configuration"]["bindings"][0]
        assert stale_pin["name"] == "branch_info" and stale_pin["binding_id"] != rebound.binding_id
        (declared_tool,) = configuration["tools"]
        assert declared_tool["name"] == "branch_info" and declared_tool["declared"]
        assert declared_tool["reason"] is None and declared_tool["source"] == "agent_default"
        assert declared_tool["binding_id"] == rebound.binding_id
        declared_at_step = []

        class ToolCapableModel:
            managed_tool_calls = supports_conversation = supports_tool_calls = True

            async def step(self, _inputs, declared):
                declared_at_step.append([tool.name for tool in declared])
                return "共享轮次按当前绑定声明工具"

        finished = await core.run_claim(shared_without_grant, ToolCapableModel(), TurnSignal())
        assert finished.reply.text == "共享轮次按当前绑定声明工具"
        assert declared_at_step == [["branch_info"]]

        proof_turn = submit(tools, "unsupported-runtime")
        target = core.model_candidate(run, slots, ())
        assert target.turn_id == proof_turn.turn_id and target.endpoint == "configured-endpoint"
        pending = core.claim_next(run, slots)
        assert pending.turn.turn_id == proof_turn.turn_id and pending.turn.delivery.exclusive

        class UnsupportedModel:
            managed_tool_calls = supports_conversation = True
            supports_tool_calls = False

            async def prepare(self, expected):
                assert expected is None
                return "prepared-revision"

            async def step(self, _inputs, declared):
                raise AssertionError("不支持工具的端点不应收到空声明降级")

        failed = await core.run_claim(pending, UnsupportedModel(), TurnSignal())
        assert failed.delivery.state == DeliveryState.FAILED
        assert failed.delivery.error == "MODEL_CONFIGURATION_UNAVAILABLE"
        assert failed.reply is None
