from ghrah.agents.branch_compaction_queue import BranchCompactionLease
from ghrah.agents.directory import AgentTemplate
from ghrah.agents.execution_policy import SlotLimits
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
