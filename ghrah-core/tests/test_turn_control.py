import asyncio
import sqlite3
from contextlib import closing
from dataclasses import replace

import pytest
from ghrah.builtin_abilities import core_tools
from ghrah.legacy.ability.package.library import AbilityLibrary
from ghrah.legacy.ability.records import ToolRef
from ghrah.legacy.agents.entity.directory import AgentTemplate
from ghrah.legacy.agents.entity.turn_state import ExecutionCheckpoint
from ghrah.legacy.agents.service.turn_signal import TurnSignal
from ghrah.legacy.communication.records import BranchTarget, TurnControlCommand
from ghrah.legacy.communication.submission import Submission
from ghrah.legacy.core import open_core
from ghrah.legacy.errors import CoreError
from ghrah.legacy.persistence.database import transaction


def command(turn, request_id):
    delivery = turn.delivery
    return TurnControlCommand(
        delivery.branch_id,
        turn.turn_id,
        delivery.delivery_id,
        delivery.execution_generation,
        request_id,
        delivery.instance_id,
    )


def _targets(core):
    agent = core.agents.create("工作者", "worker").agent_id
    first, _ = core.contexts.create_branch(agent, "主会话", "create")
    main = next(
        branch
        for branch in core.action_chains.branches(agent)
        if branch.branch_id == first["branch_id"]
    )
    fork, _ = core.contexts.fork(agent, main.branch_id, main.head_node_id, "派生分支", "fork")
    return agent, BranchTarget(agent, main.branch_id), BranchTarget(agent, fork["branch_id"])


def _send(core, target, key):
    return core.messages.accept_external_many("viewer", (target,), Submission(key, key)).deliveries[
        0
    ]


@pytest.mark.parametrize("slots", [1, 2])
def test_suspended_branch_reclaims_original_turn_after_restart(tmp_path, slots):
    path = tmp_path / "core.db"
    with open_core(path, templates=(AgentTemplate("worker"),)) as core:
        agent, a, b = _targets(core)
        first, second, peer = (
            _send(core, target, key) for target, key in ((a, "a1"), (a, "a2"), (b, "b1"))
        )
        run = core.agents.attach_run(agent, "initial")
        claim = core.messages.claim(run, slots=slots, allow_shared=True)
        assert claim.turn.delivery.delivery_id == first.delivery.delivery_id
        first = claim.turn
        paused, changed = core.messages.controls.request(agent, command(claim.turn, "soft"), "soft")
        assert changed and paused.delivery.control_state == "pausing"
        hard = command(claim.turn, "upgrade")
        assert core.messages.controls.request(agent, hard, "hard")[0].delivery.pause_mode == "hard"
        assert not core.messages.controls.request(agent, hard, "hard")[1]
        with pytest.raises(CoreError, match="不同操作"):
            core.messages.controls.request(agent, hard, "soft")

        state = ExecutionCheckpoint([first.message.prompt()])
        head = core.action_chains.head(claim.turn)
        with pytest.raises(CoreError, match="分支头"):
            core.messages.controls.suspend(claim, "old-head", state)
        assert core.messages.turn(agent, first.turn_id).delivery.control_state == "pausing"
        with closing(sqlite3.connect(path)) as fault:
            fault.execute("""
                CREATE TRIGGER reject_suspend BEFORE UPDATE OF state ON deliveries
                WHEN NEW.state = 'paused' BEGIN SELECT RAISE(ABORT, 'pause failed'); END
            """)
            with pytest.raises(sqlite3.IntegrityError, match="pause failed"):
                core.messages.controls.suspend(claim, head, state)
            assert fault.execute("SELECT checkpoint FROM turn_pauses").fetchone() == (None,)
            assert core.messages.turn(agent, first.turn_id).delivery.control_state == "pausing"
            fault.execute("DROP TRIGGER reject_suspend")
        pause = core.messages.controls.suspend(claim, head, state)
        assert pause.delivery.state == "paused"
        with pytest.raises(CoreError, match="失去"):
            core.messages.complete(claim, "已过期")

    with open_core(path) as core:
        control = command(pause, "resume")
        assert (
            core.messages.controls.request(agent, control, "resume")[0].delivery.state
            == "resume_queued"
        )
        assert not core.messages.controls.request(agent, control, "resume")[1]
        run = core.agents.attach_run(agent, "second")
        renewed = core.messages.claim(run, slots=slots, allow_shared=True)
        assert renewed.turn.delivery.delivery_id == first.delivery.delivery_id
        assert renewed.turn.delivery.delivery_id == first.delivery.delivery_id
        assert renewed.turn.delivery.sequence == first.delivery.sequence
        assert renewed.turn.delivery.execution_generation == 2
        assert renewed.checkpoint == state.encode()
        with pytest.raises(CoreError, match="代次已改变"):
            core.messages.controls.request(agent, command(pause, "stale-abort"), "abort")
        nodes = core.action_chains.history(agent, a.branch_id)
        assert nodes[0].node_id == head and nodes[0].kind == "message_adopted"
        events = core.action_chains.events.history(agent)
        assert [(e.kind, e.execution_generation) for e in events if e.turn_id == first.turn_id] == [
            ("turn_started", 1),
            ("message_adopted", 1),
            ("turn_paused", 1),
            ("turn_resume_queued", 1),
            ("turn_resumed", 2),
        ]
        other = core.messages.claim(run, slots=slots, allow_shared=True)
        if slots == 2:
            assert other.turn.delivery.delivery_id == peer.delivery.delivery_id
            assert core.messages.processing_claim(run) is None
            assert len(core.messages.active_turns(run)) == 2
        else:
            assert other is None
        assert core.messages.claim(run, slots=slots, allow_shared=True) is None
        assert core.messages.complete(renewed, "继续完成").reply.text == "继续完成"
        assert (
            core.messages.claim(run, slots=slots, allow_shared=True).turn.delivery.delivery_id
            == second.delivery.delivery_id
        )
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []


def test_failed_resume_keeps_queue_head_until_abort(tmp_path):
    with open_core(tmp_path / "core.db", templates=(AgentTemplate("worker"),)) as core:
        agent, a, b = _targets(core)
        first, second, peer = (
            _send(core, target, key) for target, key in ((a, "a1"), (a, "a2"), (b, "b1"))
        )
        run = core.agents.attach_run(agent, "one")
        claim = core.messages.claim(run, slots=2, allow_shared=True)
        first = claim.turn
        core.messages.controls.request(agent, command(claim.turn, "pause"), "hard")
        paused = core.messages.controls.suspend(
            claim,
            core.action_chains.head(claim.turn),
            ExecutionCheckpoint([first.message.prompt()]),
        )
        core.messages.controls.request(agent, command(paused, "resume"), "resume")
        scope = (agent, a.branch_id)
        snapshot = core.contexts.configuration(*scope)
        # 正常配置写入会排队。直接模拟另一写入者在恢复前推进分支头。
        chains = core.action_chains
        with transaction(chains._db):
            old = chains.configuration(*scope)
            node = chains.nodes.append(*scope, snapshot["head_node_id"], "configuration_changed")
            config = old.configuration.model_copy(update={"system_prompt": "分支头改变"})
            chains.configurations.record(a.branch_id, node, config)
        other = core.messages.claim(run, slots=2, allow_shared=True)
        assert other.turn.delivery.delivery_id == peer.delivery.delivery_id
        current = core.messages.turn(agent, first.turn_id)
        assert current.delivery.control_state == "paused"
        assert current.delivery.error == "BRANCH_HEAD_CONFLICT"
        assert core.messages.claim(run, slots=2, allow_shared=True) is None
        aborted, changed = core.messages.controls.request(agent, command(paused, "abort"), "abort")
        assert changed and aborted.delivery.error == "TURN_ABORTED"
        assert (
            core.messages.claim(run, slots=2, allow_shared=True).turn.delivery.delivery_id
            == second.delivery.delivery_id
        )


async def test_soft_pause_keeps_confirmed_reply_and_same_instance_rejects_old_claim(tmp_path):
    entered, finish = asyncio.Event(), asyncio.Event()
    calls = 0

    class Model:
        supports_conversation = True

        async def step(self, inputs, tools):
            nonlocal calls
            calls += 1
            entered.set()
            await finish.wait()
            return "已确认回复"

    with (
        open_core(tmp_path / "core.db", templates=(AgentTemplate("worker"),)) as core,
        closing(AbilityLibrary(core, None, core_tools)),
    ):
        agent, a, _ = _targets(core)
        core.abilities.grant(agent, ToolRef("ghrah.core", "0.1.0", "conversation"))
        _send(core, a, "first")
        run = core.agents.attach_run(agent, "single")
        claim = core.claim_next(run, 1)
        async with asyncio.timeout(2), asyncio.TaskGroup() as tasks:
            executing = tasks.create_task(core.run_claim(claim, Model(), TurnSignal()))
            await entered.wait()
            pause = command(claim.turn, "pause")
            assert (
                core.messages.controls.request(agent, pause, "soft")[0].delivery.control_state
                == "pausing"
            )
            finish.set()
            paused = await executing
            assert paused.delivery.state == "paused" and paused.reply is None
        core.messages.controls.request(agent, replace(pause, request_id="continue"), "resume")
        continued = core.claim_next(run, 1)
        with pytest.raises(CoreError, match="失去"):
            core.messages.abort_claim(claim)
        with pytest.raises(CoreError, match="失去"):
            core.action_chains.step(claim, "model_replied")
        assert (await core.run_claim(continued, Model(), TurnSignal())).reply.text == "已确认回复"
        assert calls == 1
