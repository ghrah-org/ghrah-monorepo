from ghrah.legacy.agents.entity.branch_compaction_queue import BranchCompactionLease
from ghrah.legacy.agents.entity.directory import AgentTemplate
from ghrah.legacy.agents.entity.execution_policy import SlotLimits
from ghrah.legacy.agents.entity.turn_contracts import ModelInputBudget
from ghrah.legacy.communication.records import (
    BranchTarget,
    RoomAddress,
)
from ghrah.legacy.communication.submission import Submission
from ghrah.legacy.core import open_core


class _Model:
    async def step(self, inputs, tools):
        assert not tools and "分支的早期历史" in inputs[-1].text
        return "摘要"


async def test_branch_summary_follows_the_branch_across_room_origins(tmp_path):
    database = tmp_path / "core.db"
    with open_core(database, templates=(AgentTemplate("worker"),)) as core:
        agent = core.agents.create("工作 Agent", "worker").agent_id
        session, _ = core.contexts.create_branch(agent, "独立上下文", "create")
        branch_id = session["branch_id"]
        main = BranchTarget(agent, branch_id)
        room = RoomAddress("project", "other-room")
        run = core.agents.attach_run(agent, "running")
        for index in range(5):
            core.messages.accept_external_many(
                "viewer", (main,), Submission(f"private-{index}", f"分支的早期历史{index}")
            )
            core.messages.complete(core.messages.claim(run), "独立会话回复")
        core.messages.accept_external_many(
            "viewer", (main,), Submission("room-1", "另一个 Room 的历史"), room=room
        )
        core.messages.complete(core.messages.claim(run), "Room 回复")

        branch = next(
            branch for branch in core.action_chains.branches(agent) if branch.branch_id == branch_id
        )
        core.branch_compactions.submit(agent, main.branch_id, branch.head_node_id, "zip")
        lease = core.claim_work(run, SlotLimits())
        assert isinstance(lease, BranchCompactionLease)
        await core.branch_compactions.compact(lease, _Model())
        assert core.branch_compactions.status(agent, main.branch_id)["summary"]

        core.messages.accept_external_many(
            "viewer", (main,), Submission("room-2", "另一个 Room 的新消息"), room=room
        )
        assert core.claim_work(run, SlotLimits(), local_compactions=(lease,)) is None
        claim = core.claim_work(run, SlotLimits())
        context = [message.text for message in core.messages.context(claim)]
        assert context[0] == "此前对话摘要：\n摘要"
        assert context[-2:] == ["另一个 Room 的历史", "Room 回复"]
        assert "分支的早期历史4" in context


def test_running_automatic_compaction_reads_as_interrupted_after_claim_aborts(tmp_path):
    with open_core(tmp_path / "core.db", templates=(AgentTemplate("worker"),)) as core:
        agent = core.agents.create("工作者", "worker").agent_id
        target = core.messages.default_target(agent)
        run = core.agents.attach_run(agent, "worker")
        core.messages.accept_external_many("viewer", (target,), Submission("input", "请求"))
        claim = core.messages.claim(run)
        observations = core.branch_compactions.observations
        observations.record_budget(claim, ModelInputBudget(500, 1024))
        observations.record_automatic(claim, "running")
        assert observations.read(target.branch_id)["automatic"]["state"] == "running"
        core.messages.abort_claim(claim)
        state = core.branch_compactions.status(agent, target.branch_id)
        assert state["budget"]["estimated_input_tokens"] is None
        assert state["automatic"] == {
            "turn_id": claim.turn.turn_id,
            "state": "interrupted",
            "reason": "CONTEXT_INTERRUPTED",
        }
