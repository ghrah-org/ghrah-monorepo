import asyncio
from contextlib import closing

import pytest
from ghrah.builtin_abilities import core_tools
from ghrah.legacy.ability.package.library import AbilityLibrary
from ghrah.legacy.ability.records import ToolRef
from ghrah.legacy.agents.entity.directory import AgentTemplate
from ghrah.legacy.agents.entity.execution_policy import SlotLimits
from ghrah.legacy.agents.service.scheduler import AgentScheduler, RunExecution
from ghrah.legacy.communication.records import BranchTarget, TurnControlCommand
from ghrah.legacy.communication.submission import Submission
from ghrah.legacy.core import open_core

CONVERSATION = ToolRef("ghrah.core", "0.1.0", "conversation")


def _attach(core, name):
    agent = core.agents.create(name, "worker")
    core.abilities.grant(agent.agent_id, CONVERSATION)
    return core.agents.attach_run(agent.agent_id, name)


def _submit(core, run, request, branch=None):
    target = branch or core.messages.default_target(run.agent_id)
    return core.messages.accept_external("timer", target, Submission(request, request)).item


def _command(turn, key):
    delivery = turn.delivery
    return TurnControlCommand(
        delivery.branch_id,
        turn.turn_id,
        delivery.delivery_id,
        delivery.execution_generation,
        key,
        delivery.instance_id,
    )


class _Model:
    supports_conversation = True

    def __init__(self):
        self.calls = []
        self.entered = asyncio.Event()
        self.release = asyncio.Event()

    async def step(self, inputs, tools):
        message = inputs[-1].text
        self.calls.append(message)
        if message == "first":
            self.entered.set()
            await self.release.wait()
        return message + "-done"


@pytest.mark.parametrize("slots", [1, 2])
async def test_agent_slots_share_one_scheduler_without_host_services(tmp_path, slots):
    with (
        open_core(tmp_path / "core.db", templates=(AgentTemplate("worker"),)) as core,
        closing(AbilityLibrary(core, None, core_tools)),
    ):
        run = _attach(core, "worker-a")
        other = _attach(core, "worker-b")
        branch, _ = core.contexts.create_branch(run.agent_id, "另一分支", "branch")
        first = _submit(core, run, "first")
        second = _submit(core, run, "second", BranchTarget(run.agent_id, branch["branch_id"]))
        peer = _submit(core, other, "peer")
        model = _Model()
        async with asyncio.timeout(5), asyncio.TaskGroup() as tasks:
            scheduler = AgentScheduler(core, tasks, SlotLimits(default=slots))
            try:
                scheduler.start(run, RunExecution(core, model))
                scheduler.start(run, RunExecution(core, model))
                scheduler.start(other, RunExecution(core, _Model()))
                await model.entered.wait()
                assert (
                    await scheduler.wait_delivery(other, peer.delivery.delivery_id)
                ).reply.text == "peer-done"
                if slots == 1:
                    assert model.calls == ["first"]
                    assert (
                        core.messages.delivery(
                            run.agent_id, second.delivery.delivery_id
                        ).delivery.state
                        == "pending"
                    )
                else:
                    assert (
                        await scheduler.wait_delivery(run, second.delivery.delivery_id)
                    ).reply.text == "second-done"
                model.release.set()
                assert (
                    await scheduler.wait_delivery(run, first.delivery.delivery_id)
                ).reply.text == "first-done"
                assert (
                    await scheduler.wait_delivery(run, second.delivery.delivery_id)
                ).reply.text == "second-done"
                assert model.calls == ["first", "second"]
            finally:
                await scheduler.close()


async def test_paused_head_returns_queued_receipt_then_resumes_without_host_query(tmp_path):
    with (
        open_core(tmp_path / "core.db", templates=(AgentTemplate("worker"),)) as core,
        closing(AbilityLibrary(core, None, core_tools)),
    ):
        run = _attach(core, "worker")
        first = _submit(core, run, "first")
        model = _Model()
        async with asyncio.timeout(5), asyncio.TaskGroup() as tasks:
            scheduler = AgentScheduler(core, tasks)
            try:
                scheduler.start(run, RunExecution(core, model))
                await model.entered.wait()
                active = core.messages.delivery(run.agent_id, first.delivery.delivery_id)
                scheduler.control(run.agent_id, _command(active, "pause"), "soft")
                model.release.set()
                paused = await scheduler.wait_delivery(run, first.delivery.delivery_id)
                assert paused.delivery.state == "paused"
                second = _submit(core, run, "second")
                assert (
                    await scheduler.wait_delivery(run, second.delivery.delivery_id)
                ).delivery.state == "pending"
                scheduler.control(run.agent_id, _command(paused, "resume"), "resume")
                resumed = await scheduler.wait_delivery(run, first.delivery.delivery_id)
                assert resumed.reply.text == "first-done"
                assert resumed.delivery.execution_generation == 2
                assert (
                    await scheduler.wait_delivery(run, second.delivery.delivery_id)
                ).reply.text == "second-done"
                assert model.calls == ["first", "second"]
            finally:
                await scheduler.close()
