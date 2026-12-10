import sqlite3
from contextlib import closing
from dataclasses import replace

from ghrah.agents.branch_compaction_queue import BranchCompactionLease
from ghrah.agents.directory import AgentTemplate
from ghrah.agents.execution_policy import SlotLimits
from ghrah.agents.model_usage import MeteredReply, TokenUsage
from ghrah.agents.turn_contracts import ModelInputBudget
from ghrah.communication.records import RoomAddress
from ghrah.communication.submission import Submission
from ghrah.core import open_core


class _Model:
    async def step(self, inputs, tools):
        assert not tools and "需隔离的历史" in inputs[-1].text
        return "摘要"


async def test_branch_summary_isolated_from_other_room_on_same_core_branch(tmp_path):
    database = tmp_path / "core.db"
    with open_core(database, templates=(AgentTemplate("worker"),)) as core:
        agent = core.agents.create("工作 Agent", "worker").agent_id
        session, _ = core.contexts.create(agent, "独立上下文", "create")
        session_id = session["session_id"]
        main = core.messages.default_target(agent, session_id)
        room = RoomAddress("project", "other-room")
        run = core.agents.attach_run(agent, "running")
        for index in range(5):
            core.messages.accept_external_many(
                "viewer", (main,), Submission(f"private-{index}", f"需隔离的历史{index}")
            )
            core.messages.complete(core.messages.claim(run), "独立会话回复")
        core.messages.accept_external_many(
            "viewer", (main,), Submission("room-1", "另一个 Room 的历史"), room=room
        )
        core.messages.complete(core.messages.claim(run), "Room 回复")

        (branch,) = core.action_chains.branches(agent, session_id)
        core.branch_compactions.submit(
            agent, session_id, main.branch_id, branch.head_node_id, "zip"
        )
        lease = core.claim_work(run, SlotLimits())
        assert isinstance(lease, BranchCompactionLease)
        await core.branch_compactions.compact(lease, _Model())
        assert core.branch_compactions.status(agent, session_id, main.branch_id)["summary"]

        core.messages.accept_external_many(
            "viewer", (main,), Submission("room-2", "另一个 Room 的新消息"), room=room
        )
        assert core.claim_work(run, SlotLimits(), local_compactions=(lease,)) is None
        claim = core.claim_work(run, SlotLimits())
        assert [message.text for message in core.messages.context(claim)] == [
            "另一个 Room 的历史",
            "Room 回复",
        ]


def test_running_automatic_compaction_reads_as_interrupted_after_claim_aborts(tmp_path):
    with open_core(tmp_path / "core.db", templates=(AgentTemplate("worker"),)) as core:
        agent = core.agents.create("工作者", "worker").agent_id
        (session,) = core.agents.sessions(agent)
        target = core.messages.default_target(agent, session.session_id)
        run = core.agents.attach_run(agent, "worker")
        core.messages.accept_external_many("viewer", (target,), Submission("input", "请求"))
        claim = core.messages.claim(run)
        observations = core.branch_compactions.observations
        observations.record_budget(claim, ModelInputBudget(500, 1024))
        observations.record_automatic(claim, "running")
        assert observations.read(target.branch_id)["automatic"]["state"] == "running"
        core.messages.abort_claim(claim)
        state = core.branch_compactions.status(agent, session.session_id, target.branch_id)
        assert state["budget"]["estimated_input_tokens"] is None
        assert state["automatic"] == {
            "turn_id": claim.turn.turn_id,
            "state": "interrupted",
            "reason": "CONTEXT_INTERRUPTED",
        }


def test_v17_branch_usage_backfills_dialogue_without_guessing_compaction_owner(tmp_path):
    path = tmp_path / "core.db"
    with open_core(path, templates=(AgentTemplate("worker"),)) as core:
        agent = core.agents.create("工作者", "worker").agent_id
        (session,) = core.agents.sessions(agent)
        target = core.messages.default_target(agent, session.session_id)
        run = core.agents.attach_run(agent, "worker")
        core.messages.accept_external_many("viewer", (target,), Submission("input", "请求"))
        claim = core.messages.claim(run)
        reply = MeteredReply("reply", None, None, "答复", None, TokenUsage(10, 2))
        core.usage.record(claim, reply)
        core.usage.record_compaction(claim.turn, replace(reply, call_id="old-summary"))
        core.messages.complete(claim, reply.text)
        (original_branch,) = core.action_chains.branches(agent, session.session_id)
        fork, _ = core.contexts.fork(
            agent,
            session.session_id,
            target.branch_id,
            original_branch.head_node_id,
            "派生分支",
            "fork",
        )

    with closing(sqlite3.connect(path)) as db, db:
        db.execute("DROP TABLE branch_context_observations")
        db.execute("DROP INDEX model_usage_by_branch")
        db.execute("ALTER TABLE model_usage DROP COLUMN branch_id")
        db.execute("PRAGMA user_version = 17")

    with open_core(path) as core:
        branches = core.action_chains.branches(agent, session.session_id)
        assert original_branch in branches
        assert {branch.branch_id for branch in branches} == {target.branch_id, fork["branch_id"]}
        branch_usage = core.usage.for_branch(target.branch_id, None)
        assert set(branch_usage) == {"dialogue"}
        assert branch_usage["dialogue"]["input_tokens"] == 10
        assert core.usage.summary(agent, "all", None)["totals"]["input_tokens"] == 20
        assert core.usage.for_branch(fork["branch_id"], None) == {}
        core.usage.record_compaction(
            claim.turn, replace(reply, call_id="fork-summary"), branch_id=fork["branch_id"]
        )
        assert core.usage.for_branch(fork["branch_id"], None)["compaction"]["input_tokens"] == 10
        assert core.usage.for_branch(target.branch_id, None) == branch_usage
