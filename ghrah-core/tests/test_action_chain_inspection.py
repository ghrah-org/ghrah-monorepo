from contextlib import closing

import pytest
from ghrah.ability.builtin.core_tools import core_tools
from ghrah.ability.package.library import AbilityLibrary
from ghrah.agents.directory import AgentTemplate, ProjectAgentSource
from ghrah.agents.managed_tools import ManagedToolLedger
from ghrah.agents.turn_state import ToolCall
from ghrah.communication.records import RoomAddress
from ghrah.core import open_core
from ghrah.errors import CoreError
from ghrah_core.project_runtime.project_agents import ProjectAgents
from ghrah_core.project_runtime.room_messages import RoomMessages


def create_agent(core, project_id, request):
    return core.agents.create_project_agent(
        ProjectAgentSource(project_id, request, request, 1, 1, 0), AgentTemplate("worker"), tuple
    )[0]


def test_room_head_inspection_and_cold_lineage(tmp_path):
    database = tmp_path / "core.sqlite3"
    project_id, room_id = "a" * 32, "b" * 32
    failure = "运行失败\n" + "堆栈\n" * 3000 + "最后一行"
    with (
        open_core(database) as core,
        closing(AbilityLibrary(core, None, core_tools)) as library,
    ):
        agent_id = create_agent(core, project_id, "agent")
        graph = ProjectAgents(core, library)
        messages = RoomMessages(core)
        room = RoomAddress(project_id, room_id)
        primary, _ = core.contexts.ensure_default_branch(agent_id, room=room)
        scope = {"project_id": project_id, "agent_id": agent_id, "room_id": room_id}
        main = {**scope, "branch_id": primary.branch_id}
        request = {**main, "client_request_id": "first", "allow_new": True, "text": "开始"}
        receipt = messages.append(**request).value
        assert receipt["branch_head"] == {
            "branch_id": primary.branch_id,
            "head_node_id": primary.head_node_id,
        }
        run = core.agents.attach_run(agent_id, "runner")
        claim = core.messages.claim(run)
        ledger = ManagedToolLedger(core.action_chains.nodes._db)
        ledger.plan(claim, 1, (ToolCall("one", "read", {}), ToolCall("two", "write", {})), (), None)
        first, second = ledger.batch(claim, 1)
        core.action_chains.step(claim, "tool_requested", call_id="one", tool_name="read")
        ledger.start(claim, first)
        ledger.finish(claim, first, "第一步输出", None)
        anchor = core.action_chains.step(claim, "tool_returned", call_id="one", tool_name="read")
        ledger.start(claim, second)
        core.action_chains.step(claim, "tool_requested", call_id="two", tool_name="write")
        turn_id = claim.turn.turn_id
        active = graph.invoke("project_agent_chain_turn", {**main, "turn_id": turn_id}).value
        assert active["text"] == "开始" and active["state"] == "processing"
        assert active["calls"] == {"completed": 1, "running": 1, "pending": 0}
        assert any("第一步输出" in (step["output"] or "") for step in active["steps"])
        fork, _ = core.contexts.fork(agent_id, primary.branch_id, anchor, "派生", "fork")
        fork_scope = {**scope, "branch_id": fork["branch_id"]}
        ledger.finish(claim, second, "分叉之后", None)
        core.action_chains.step(claim, "tool_returned", call_id="two", tool_name="write")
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
            graph.invoke("project_agent_chain_node", {**fork_scope, "node_id": failed.node_id})
        assert core.archives.seal_branch(agent_id, primary.branch_id, "cold")

        addresses = [
            {"branch_id": item, "room_id": room_id}
            for item in (primary.branch_id, fork["branch_id"])
        ]
        topology = graph.invoke(
            "project_agent_chain_topology",
            {
                "project_id": project_id,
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
                    "project_id": project_id,
                    "agent_id": agent_id,
                    "branches": addresses * 4,
                },
            )

    with open_core(database) as core, closing(AbilityLibrary(core, None, core_tools)) as library:
        graph = ProjectAgents(core, library)
        result = graph.invoke("project_agent_chain_node", {**main, "node_id": failed.node_id}).value
        assert result["turn_id"] == turn_id
        log = result["failure_log"]
        chunks = [log["text"]]
        while log["next_offset"] is not None:
            log = graph.invoke(
                "project_agent_chain_node",
                {
                    **main,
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
        agent_id = create_agent(core, project_id, "sort")
        room = RoomAddress(project_id, "d" * 32)
        room_branch, _ = core.contexts.ensure_default_branch(agent_id, room=room)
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
        scope = {"project_id": project_id, "agent_id": agent_id, "order": "message"}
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
        assert len({item["branch_id"] for item in items}) == len(items) == 24
        assert all(item["received_at"] is None for item in items[1:])
        assert all(item["activity_at"] for item in items)


def test_room_accepts_existing_named_and_empty_independent_branches(tmp_path):
    with (
        open_core(tmp_path / "core.sqlite3") as core,
        closing(AbilityLibrary(core, None, core_tools)) as library,
    ):
        project_id = "a" * 32
        agent_id = create_agent(core, project_id, "join-target")
        graph = ProjectAgents(core, library)
        room = RoomAddress(project_id, "b" * 32)
        scope = {"project_id": project_id, "agent_id": agent_id, "room_id": room.room_id}

        standalone, _ = core.contexts.create_branch(agent_id, "独立准备", "standalone")
        options = graph.invoke(
            "project_agent_branch_directory",
            {
                "project_id": project_id,
                "agent_id": agent_id,
                "join_room_id": room.room_id,
            },
        ).value
        option = next(
            item for item in options["items"] if item["branch_id"] == standalone["branch_id"]
        )
        assert option["attachable"] and option["room_id"] is None

        action = "project_agent_branch_default"
        attached = graph.invoke(
            action, {**scope, "branch_id": standalone["branch_id"], "attach_independent": True}
        ).value
        assert attached["changed"] and attached["head_node_id"] == standalone["head_node_id"]
        original = graph.invoke(action, {**scope, "branch_id": attached["branch_id"]}).value
        assert not original["changed"] and original["head_node_id"] == attached["head_node_id"]
        other_room = {**scope, "room_id": "c" * 32}
        with pytest.raises(CoreError) as failure:
            graph.invoke(
                action,
                {**other_room, "branch_id": attached["branch_id"], "attach_independent": True},
            )
        assert failure.value.code == "BRANCH_SCOPE_CONFLICT"
        new = graph.invoke(
            action, {**other_room, "name": "新建 Room 分支", "request_id": "new"}
        ).value
        assert new["room_id"] == other_room["room_id"]
        assert (
            core.action_chains.history(agent_id, new["branch_id"])[0].kind
            == "configuration_changed"
        )
        receipt = (
            RoomMessages(core)
            .append(
                **scope,
                branch_id=attached["branch_id"],
                client_request_id="room-send",
                allow_new=True,
                text="接入后收件",
            )
            .value
        )
        assert receipt["branch_head"]["head_node_id"] == standalone["head_node_id"]
