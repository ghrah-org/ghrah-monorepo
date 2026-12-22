import pytest
from ghrah.legacy.agents.entity.directory import AgentTemplate
from ghrah.legacy.agents.entity.execution_policy import SlotLimits
from ghrah.legacy.agents.entity.turn_contracts import TurnAdmission
from ghrah.legacy.communication.records import BranchTarget
from ghrah.legacy.communication.submission import Submission
from ghrah.legacy.core import open_core
from ghrah.legacy.errors import CoreError


def _configure(core, agent_id, value, revision, limits=SlotLimits()):
    return core.agents.configure_execution(
        agent_id, configured_slots=value, expected_revision=revision, limits=limits
    )


def _queue(core, agent_id, name):
    session, _ = core.contexts.create_branch(agent_id, name, f"session-{name}")
    branch = next(
        branch
        for branch in core.action_chains.branches(agent_id)
        if branch.branch_id == session["branch_id"]
    )
    target = BranchTarget(agent_id, branch.branch_id)
    return core.messages.accept_external_many(
        "viewer", (target,), Submission(name, name)
    ).deliveries[0]


def test_execution_policy_persists_and_has_independent_revision(tmp_path):
    path = tmp_path / "core.db"
    with open_core(path, templates=(AgentTemplate("worker"),)) as core:
        agent = core.agents.create("工作者", "worker")
    limits = SlotLimits(default=2, maximum=4)
    with open_core(path) as core:
        inherited = core.agents.execution_policy(agent.agent_id, limits)
        assert (inherited.configured_slots, inherited.effective_slots, inherited.revision) == (
            None,
            2,
            0,
        )
        for invalid in (True, 0, 5):
            with pytest.raises(CoreError) as error:
                _configure(core, agent.agent_id, invalid, 0, limits)
            assert error.value.code == "INVALID_ARGUMENT"
        configured, changed = _configure(core, agent.agent_id, 4, 0, limits)
        assert changed and configured.revision == 1 and configured.effective_slots == 4
        assert _configure(core, agent.agent_id, 4, 1, limits) == (configured, False)
        with pytest.raises(CoreError) as conflict:
            _configure(core, agent.agent_id, 2, 0, limits)
        assert conflict.value.code == "AGENT_EXECUTION_CONFLICT"
        assert core.agents.get(agent.agent_id).config_revision == agent.config_revision
        core.agents.update_config(
            agent.agent_id,
            expected_revision=agent.config_revision,
            model_endpoint="other",
            system_prompt="更新模型配置",
        )
        assert core.agents.execution_policy(agent.agent_id, limits) == configured

    with open_core(path) as core:
        narrower = SlotLimits(maximum=2)
        policy = core.agents.execution_policy(agent.agent_id, narrower)
        assert (policy.configured_slots, policy.effective_slots, policy.revision) == (4, 2, 1)
        with pytest.raises(CoreError) as error:
            _configure(core, agent.agent_id, 3, 1, narrower)
        assert error.value.code == "INVALID_ARGUMENT"
        reset, changed = _configure(core, agent.agent_id, None, 1, narrower)
        assert changed and (reset.configured_slots, reset.effective_slots, reset.revision) == (
            None,
            1,
            2,
        )


def test_policy_claim_counts_processing_and_local_cleanup_without_overlap(tmp_path):
    limits = SlotLimits()
    with open_core(tmp_path / "core.db", templates=(AgentTemplate("worker"),)) as core:
        agent = core.agents.create("工作者", "worker").agent_id
        turns = [_queue(core, agent, str(index)) for index in range(6)]
        run = core.agents.attach_run(agent, "active")
        core_messages = core.messages

        def claim(*local, admission=TurnAdmission.SHARED):
            return core_messages.claim(
                run, slots=limits, admission=admission, local_deliveries=local
            )

        old = claim(admission=TurnAdmission.EXCLUSIVE)
        assert old is not None and old.turn.delivery.delivery_id == turns[0].delivery.delivery_id
        assert old.turn.delivery.exclusive
        assert claim() is None
        core_messages.complete(old, "完成独占")
        _configure(core, agent, 4, 0)
        assert claim(old.turn.delivery) is None
        assert core_messages.scheduling_status(
            run, limits, TurnAdmission.SHARED, (old.turn.delivery,)
        ) == (1, "exclusive_running")

        claims = [claim() for _ in range(4)]
        assert all(item is not None for item in claims)
        assert [item.turn.delivery.delivery_id for item in claims] == [
            turn.delivery.delivery_id for turn in turns[1:5]
        ]
        assert core_messages.scheduling_status(
            run, limits, TurnAdmission.SHARED, tuple(item.turn.delivery for item in claims)
        ) == (4, "slot_limit")
        _configure(core, agent, 2, 1)
        for item in claims[:3]:
            assert claim() is None
            core_messages.complete(item, "自然完成")
        assert len(core_messages.active_turns(run)) == 1
        assert claim(claims[2].turn.delivery, claims[3].turn.delivery) is None
        followup = claim(claims[3].turn.delivery)
        assert (
            followup is not None
            and followup.turn.delivery.delivery_id == turns[5].delivery.delivery_id
        )
