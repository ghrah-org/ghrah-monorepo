from contextlib import closing
from dataclasses import asdict, replace

import pytest
from ghrah.ability.builtin.core_tools import core_tools
from ghrah.ability.package.library import AbilityLibrary
from ghrah.ability.records import ToolRef
from ghrah.agents.directory import AgentTemplate
from ghrah.agents.execution_policy import SlotLimits
from ghrah.agents.turn_contracts import TextOnlyModel
from ghrah.agents.turn_executor import TurnSignal
from ghrah.agents.turn_state import ExecutionCheckpoint
from ghrah.chat.actor import Message
from ghrah.chat.content import ContentBlock
from ghrah.communication.records import (
    BranchTarget,
    DeliveryState,
    DeliveryTarget,
    RoomAddress,
    TurnControlCommand,
)
from ghrah.communication.submission import Submission
from ghrah.core import open_core
from ghrah.errors import CoreError


def test_branch_addresses_are_frozen_and_claimed_serially(tmp_path):
    database = tmp_path / "core.sqlite3"
    request = Submission("to-two-branches", "同一会话的两个收件分支")
    with open_core(database, templates=(AgentTemplate("worker"),)) as core:
        agent = core.agents.create("工作 Agent", "worker").agent_id
        session, _ = core.contexts.create(agent, "执行上下文", "create")
        session_id = session["session_id"]
        main = core.messages.default_target(agent, session_id)
        (base,) = core.action_chains.branches(agent, session_id)
        fork, _ = core.contexts.fork(
            agent, session_id, main.branch_id, base.head_node_id, "派生", "fork"
        )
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
            core.messages.accept_external_many(
                "viewer", (main, DeliveryTarget(agent, session_id)), Submission("double", "重复")
            )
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
        history = core.action_chains.history(agent, session_id, derived.branch_id)
        assert [node.kind for node in history] == ["turn_completed", "turn_started", "root"]
        assert history[0].branch_id == derived.branch_id

    with open_core(database) as core:
        replay = core.messages.accept_external_many(
            "viewer", (derived, DeliveryTarget(agent, session_id)), request, allow_new=False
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
        (source_session,) = core.agents.sessions(source)
        (receiver_session,) = core.agents.sessions(receiver)
        recipient = core.messages.default_target(receiver, receiver_session.session_id)
        run = core.agents.attach_run(source, "sender")
        core.messages.accept_external(
            "viewer",
            core.messages.default_target(source, source_session.session_id),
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
        assert core.messages.sent(source, source_session.session_id) == (turn,)


def test_inherited_attachment_serializes_only_the_visible_room(tmp_path):
    room = RoomAddress("project", "room")
    with open_core(tmp_path / "core.sqlite3", templates=(AgentTemplate("worker"),)) as core:
        agent = core.agents.create("工作 Agent", "worker").agent_id
        session, _ = core.contexts.create(agent, "执行上下文", "create")
        session_id = session["session_id"]
        main = core.messages.default_target(agent, session_id)
        run = core.agents.attach_run(agent, "first-run")
        slots = SlotLimits(default=2)
        reference = ContentBlock("file", "a" * 32)
        core.messages.accept_external_many(
            "viewer", (main,), Submission("attachment", "", (reference,)), room=room
        )
        original = core.claim_next(run, slots)
        assert original is not None and original.turn.delivery.exclusive
        core.messages.complete(original, "收到文件")

        (base,) = core.action_chains.branches(agent, session_id)
        fork, _ = core.contexts.fork(
            agent, session_id, main.branch_id, base.head_node_id, "派生", "fork"
        )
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
        unrelated = core.claim_next(run, slots)
        assert unrelated is not None and not unrelated.turn.delivery.exclusive
        assert core.messages.context(unrelated) == ()
        assert core.scheduling_status(run, slots, ()) == (1, "exclusive_wait")
        assert core.claim_next(run, slots) is None
        core.messages.complete(unrelated, "已回复另一个 Room")

        inherits = core.claim_next(run, slots)
        assert inherits is not None and inherits.turn.delivery.exclusive
        assert core.messages.context(inherits)[0].blocks == (reference,)


async def test_admission_uses_candidate_tools_and_preserves_original_exclusive_turn(tmp_path):
    ref = ToolRef("ghrah.core", "0.1.0", "session_info")
    conversation = ToolRef("ghrah.core", "0.1.0", "conversation")
    slots = SlotLimits(default=2)
    with (
        open_core(tmp_path / "core.sqlite3", templates=(AgentTemplate("test"),)) as core,
        closing(AbilityLibrary(core, None, core_tools)),
    ):
        agent = core.agents.create("执行器", "test").agent_id

        def new_branch(name):
            session = core.contexts.create(agent, name, name)[0]["session_id"]
            return session, core.messages.default_target(agent, session)

        (session_a, plain_a), (session_b, plain_b), (tool_session, tools) = (
            new_branch(name) for name in ("plain-a", "plain-b", "tools")
        )
        for session_id, target in ((session_a, plain_a), (session_b, plain_b)):
            plain_scope = (agent, session_id, target.branch_id)
            before = core.contexts.configuration(*plain_scope)
            core.contexts.configure(
                *plain_scope,
                before["head_node_id"],
                {**before["configuration"], "tool_mode": "text_only"},
                f"plain-{session_id}",
            )
        for tool in (ref, conversation):
            core.abilities.grant(agent, tool)
        scope = (agent, tool_session, tools.branch_id)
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
        first, second = core.claim_next(run, slots), core.claim_next(run, slots)
        assert first.turn.turn_id == a.turn_id and not first.turn.delivery.exclusive
        assert second.turn.turn_id == b.turn_id and not second.turn.delivery.exclusive
        core.messages.complete(second, "先完成")
        assert core.scheduling_status(run, slots, ()) == (1, "exclusive_wait")
        target = core.model_candidate(run, slots, ())
        assert target.turn_id == guarded.turn_id and target.endpoint == "configured-endpoint"
        stale = TextOnlyModel(replace(target, endpoint="different"), "unrelated")
        assert core.claim_next(run, slots, text_only_model=stale) is None

        core.messages.complete(first, "释放共享槽")
        claim = core.claim_next(run, slots)
        assert claim.turn.turn_id == guarded.turn_id and claim.turn.delivery.exclusive
        assert claim.configuration.source_node_id == selected["source_node_id"]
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
        assert (
            concurrently.turn.turn_id == later.turn_id and not concurrently.turn.delivery.exclusive
        )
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
        assert core.scheduling_status(run, slots, ()) == (1, "exclusive_wait")
        assert core.claim_next(run, slots) is None
        core.messages.complete(concurrently, "释放共享槽")
        resumed = core.claim_next(run, slots)
        assert resumed.turn.delivery.exclusive and resumed.turn.delivery.execution_generation == 2
        assert resumed.configuration == claim.configuration
        assert resumed.tool_policy == claim.tool_policy
        core.messages.complete(resumed, "继续完成")

        now_unavailable = submit(tools, "revoked-choice")
        shared_without_grant = core.claim_next(run, slots)
        assert shared_without_grant.turn.turn_id == now_unavailable.turn_id
        assert not shared_without_grant.turn.delivery.exclusive

        core.abilities.grant(agent, ref)
        core.abilities.bind(agent, "session_info", ref)

        class ToolCapableModel:
            managed_tool_calls = supports_conversation = supports_tool_calls = True

            async def step(self, _inputs, declared):
                assert not declared
                return "共享轮次维持纯文本"

        finished = await core.run_claim(shared_without_grant, ToolCapableModel(), TurnSignal())
        assert finished.reply.text == "共享轮次维持纯文本"

        before = core.contexts.configuration(*scope)
        assert before["tools"][0]["reason"] == "BINDING_MISMATCH"
        core.contexts.configure(
            *scope,
            before["head_node_id"],
            before["configuration"],
            "select-new-binding",
            tool_selection=[{"ref": asdict(ref)}],
        )
        proof_turn = submit(tools, "text-only-proof")
        target = core.model_candidate(run, slots, ())
        evidence = TextOnlyModel(target, "proven-revision")
        shared = core.claim_work(run, slots, text_only_model=evidence)
        assert shared.turn.turn_id == proof_turn.turn_id and not shared.turn.delivery.exclusive
        assert shared.endpoint_revision == "proven-revision"

        class Model:
            managed_tool_calls = supports_conversation = True
            supports_tool_calls = False

            async def prepare(self, expected):
                assert expected == "proven-revision"
                return expected

            async def step(self, _inputs, declared):
                assert not declared
                return "按核定修订执行"

        assert (await core.run_claim(shared, Model(), TurnSignal())).reply.text == "按核定修订执行"
