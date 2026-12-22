from contextlib import closing

import pytest
from ghrah.builtin_abilities import core_tools
from ghrah.legacy.ability.package.library import AbilityLibrary
from ghrah.legacy.agents.entity.directory import AgentTemplate
from ghrah.legacy.agents.entity.turn_state import ToolCall
from ghrah.legacy.agents.service.managed_tools import ManagedToolLedger
from ghrah.legacy.communication.records import RoomAddress
from ghrah.legacy.core import open_core
from ghrah.legacy.errors import CoreError
from ghrah.project_runtime.contracts import SUBJECT_PRINCIPAL
from ghrah.project_runtime.project_agents import ProjectAgents
from ghrah.project_runtime.room_messages import RoomMessages


def create_agent(core, request):
    return core.agents.create_once(
        principal=SUBJECT_PRINCIPAL,
        request_id=request,
        name=request,
        fingerprint=request,
        template=AgentTemplate("worker", max_iterations=1, communication_timeout=0),
    )[0]


def test_room_head_inspection_and_cold_lineage(tmp_path):
    database = tmp_path / "core.sqlite3"
    project_id, room_id = "a" * 32, "b" * 32
    failure = "运行失败\n" + "堆栈\n" * 3000 + "最后一行"
    with (
        open_core(database) as core,
        closing(AbilityLibrary(core, None, core_tools)) as library,
    ):
        agent_id = create_agent(core, "agent")
        graph = ProjectAgents(core, library)
        messages = RoomMessages(core)
        primary = core.action_chains.default_branch(agent_id)
        scope = {"project_id": project_id, "agent_id": agent_id, "room_id": room_id}
        main = {**scope, "branch_id": primary.branch_id}
        branch_scope = {"agent_id": agent_id, "branch_id": primary.branch_id}
        request = {**main, "client_request_id": "first", "allow_new": True, "text": "开始"}
        receipt = messages.append(**request).value
        assert receipt["branch_head"] == {
            "branch_id": primary.branch_id,
            "head_node_id": primary.head_node_id,
        }
        run = core.agents.attach_run(agent_id, "runner")
        claim = core.messages.claim(run)
        ledger = ManagedToolLedger(core.action_chains.nodes._db)
        head = core.action_chains.head(claim.turn)
        core.action_chains.step(claim, "model_requested", expected_head=head, call_id="model")
        head = core.usage.record_reply(core.action_chains, claim, head, "调用工具", "model")
        ledger.plan(
            claim,
            1,
            (ToolCall("one", "read", {}), ToolCall("two", "write", {})),
            (),
            None,
            decision_node_id=head,
        )
        first, second = ledger.batch(claim, 1)
        ledger.start(claim, first)
        core.action_chains.step(
            claim, "tool_requested", expected_head=head, call_id="one", tool_name="read"
        )
        ledger.finish(claim, first, "第一步输出", None)
        collecting = graph.invoke(
            "project_agent_chain_turn", {**main, "turn_id": claim.turn.turn_id}
        ).value
        assert collecting["received_count"] == 1 and collecting["calls"]["completed"] == 0
        assert collecting["steps"][-1]["tool_position"] == 0
        assert collecting["steps"][-1]["node_id"] is None
        with pytest.raises(CoreError, match="轮次不属于当前渠道"):
            graph.invoke(
                "project_agent_chain_turn",
                {**main, "room_id": "d" * 32, "turn_id": claim.turn.turn_id},
            )
        anchor = core.action_chains.step(
            claim, "tool_returned", expected_head=head, call_id="one", tool_name="read"
        )
        ledger.start(claim, second)
        core.action_chains.step(
            claim, "tool_requested", expected_head=anchor, call_id="two", tool_name="write"
        )
        turn_id = claim.turn.turn_id
        active = graph.invoke("project_agent_chain_turn", {**main, "turn_id": turn_id}).value
        assert active["text"] == "开始" and active["state"] == "processing"
        assert active["calls"] == {"completed": 1, "running": 1, "pending": 0}
        assert any("第一步输出" in (step["output"] or "") for step in active["steps"])
        fork, _ = core.contexts.fork(agent_id, primary.branch_id, anchor, "派生", "fork")
        fork_scope = {**scope, "branch_id": fork["branch_id"]}
        ledger.finish(claim, second, "分叉之后", None)
        core.action_chains.step(
            claim, "tool_returned", expected_head=anchor, call_id="two", tool_name="write"
        )
        core.messages.fail(claim, "MODEL_FAILED", diagnostic=failure)
        failed = core.action_chains.history(agent_id, primary.branch_id, limit=1)[0]
        replay = messages.append(**request).value
        assert replay["message_id"] == receipt["message_id"] and not replay["created"]
        assert replay["branch_head"]["head_node_id"] == failed.node_id

        clipped = graph.invoke("project_agent_chain_turn", {**fork_scope, "turn_id": turn_id}).value
        assert clipped["state"] == "clipped"
        assert (
            clipped["reply"] is None and clipped["error"] is None and clipped["finished_at"] is None
        )
        assert clipped["calls"] == {"completed": 1, "running": 0, "pending": 0}
        assert all(step["tool_name"] != "write" for step in clipped["steps"])
        with pytest.raises(CoreError, match="节点不属于"):
            graph.invoke(
                "project_agent_chain_node",
                {"agent_id": agent_id, "branch_id": fork["branch_id"], "node_id": failed.node_id},
            )
        assert core.archives.seal_branch(agent_id, primary.branch_id, "cold")

        addresses = [{"branch_id": item} for item in (primary.branch_id, fork["branch_id"])]
        topology = graph.invoke(
            "project_agent_chain_topology",
            {
                "agent_id": agent_id,
                "branches": addresses,
            },
        ).value
        assert topology["lanes"][1]["head_node_id"] == anchor
        assert any(point["node_id"] == anchor for point in topology["lanes"][0]["path"])
        with pytest.raises(CoreError):
            graph.invoke(
                "project_agent_chain_topology",
                {
                    "agent_id": agent_id,
                    "branches": addresses * 4,
                },
            )

    with open_core(database) as core, closing(AbilityLibrary(core, None, core_tools)) as library:
        graph = ProjectAgents(core, library)
        result = graph.invoke(
            "project_agent_chain_node", {**branch_scope, "node_id": failed.node_id}
        ).value
        assert result["turn_id"] == turn_id
        log = result["failure_log"]
        chunks = [log["text"]]
        while log["next_offset"] is not None:
            log = graph.invoke(
                "project_agent_chain_node",
                {
                    **branch_scope,
                    "node_id": failed.node_id,
                    "diagnostic_after": log["next_offset"],
                },
            ).value["failure_log"]
            chunks.append(log["text"])
        assert "".join(chunks) == failure


def test_activity_order_and_pagination(tmp_path):
    with (
        open_core(tmp_path / "core.sqlite3") as core,
        closing(AbilityLibrary(core, None, core_tools)) as library,
    ):
        project_id = "c" * 32
        agent_id = create_agent(core, "sort")
        room = RoomAddress(project_id, "d" * 32)
        room_branch = core.action_chains.default_branch(agent_id)
        messages = RoomMessages(core)
        messages.append(
            project_id=project_id,
            room_id=room.room_id,
            agent_id=agent_id,
            client_request_id="one",
            branch_id=room_branch.branch_id,
            allow_new=True,
            text="已投递",
        )
        for index in range(22):
            core.contexts.create_branch(agent_id, f"分支 {index}", f"create-{index}")
        graph = ProjectAgents(core, library)
        scope = {"agent_id": agent_id, "order": "message"}
        first = graph.invoke("project_agent_branch_directory", scope).value
        assert first["items"][0]["branch_id"] == room_branch.branch_id
        assert first["items"][0]["received_at"]
        after = graph.invoke(
            "project_agent_branch_directory",
            {
                **scope,
                "cursor": first["next_cursor"],
            },
        ).value
        items = first["items"] + after["items"]
        assert len({item["branch_id"] for item in items}) == len(items) == 23
        assert all(item["received_at"] is None for item in items[1:])
        assert all(item["activity_at"] for item in items)
