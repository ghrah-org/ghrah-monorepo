import asyncio
from contextlib import closing

import pytest
from ghrah.builtin_abilities import core_tools
from ghrah.legacy.ability.package.library import AbilityLibrary
from ghrah.legacy.ability.records import AbilityPackage, ToolRef, ToolSpec
from ghrah.legacy.agents.entity.directory import AgentTemplate
from ghrah.legacy.agents.entity.turn_state import ToolCall, ToolResult
from ghrah.legacy.communication.records import DeliveryState
from ghrah.legacy.communication.submission import Submission
from ghrah.legacy.core import open_core
from ghrah.legacy.errors import CoreError

TOOL = ToolRef("example", "1.0.0", "echo")
PACKAGE = AbilityPackage("example", "1.0.0", (ToolSpec("echo", "返回测试文本"),))


async def test_real_tool_turn_writes_linked_nodes_and_continues_after_reopen(tmp_path):
    database = tmp_path / "core.sqlite3"

    async def echo(_run, arguments):
        return arguments["input"]

    class Model:
        supports_conversation = True

        async def step(self, inputs, tools):
            assert [tool.name for tool in tools] == ["echo"]
            if not isinstance(inputs[-1], ToolResult):
                return ToolCall("echo-1", "echo", {"input": "工具结果"})
            assert inputs[-1] == ToolResult("echo-1", "工具结果")
            return "已完成"

    with (
        open_core(database, templates=(AgentTemplate("test"),), tools={TOOL: echo}) as core,
        closing(AbilityLibrary(core, None, core_tools)),
    ):
        agent = core.agents.create("甲", "test")
        agent_id = agent.agent_id
        other = core.agents.create("乙", "test").agent_id
        core.abilities.catalog.install(PACKAGE)
        core.abilities.grant(agent_id, TOOL)
        core.abilities.bind(agent_id, "echo", TOOL)
        core.abilities.grant(agent_id, ToolRef("ghrah.core", "0.1.0", "conversation"))
        run = core.agents.attach_run(agent_id, "first-run")
        accepted = core.messages.accept_external(
            "viewer", core.messages.default_target(agent_id), Submission("1", "运行")
        )
        assert core.action_chains.branches(agent_id) == (
            core.action_chains.default_branch(agent_id),
        )

        turn = await core.run_next(run, Model())
        assert turn.reply.text == "已完成"
        assert turn.delivery.delivery_id == accepted.item.delivery.delivery_id
        (branch,) = core.action_chains.branches(agent_id)
        assert branch.name == "main"
        newest = core.action_chains.history(agent_id, branch.branch_id, limit=3)
        older = core.action_chains.history(agent_id, branch.branch_id, before=newest[-1].sequence)
        nodes = tuple(reversed(newest + older))
        events = core.action_chains.events.history(agent_id)
        assert [event.kind for event in events] == [
            "branch_created",
            "root",
            "delivery_accepted",
            "turn_started",
            "message_adopted",
            "model_requested",
            "model_dispatched",
            "model_received",
            "model_replied",
            "tool_requested",
            "tool_received",
            "tool_returned",
            "model_requested",
            "model_dispatched",
            "model_received",
            "model_replied",
            "turn_completed",
        ]
        assert [node.kind for node in nodes] == [
            "root",
            "message_adopted",
            "model_replied",
            "tool_returned",
            "model_replied",
        ]
        assert [(e.event_id, e.node_id) for e in events if e.node_id] == [
            (n.event_id, n.node_id) for n in nodes
        ]
        assert events[3].batch_id == events[4].batch_id
        assert events[9].base_node_id == nodes[2].node_id
        assert events[9].cause_id == events[8].event_id
        assert events[10].cause_id == events[9].event_id
        assert events[11].cause_id == events[10].event_id
        assert events[11].batch_id != events[10].batch_id
        assert events[-1].base_node_id == nodes[-1].node_id
        assert nodes[0].parent_node_id is None and nodes[0].turn_id is None
        assert nodes[-1].node_id == branch.head_node_id
        assert [node.parent_node_id for node in nodes[1:]] == [node.node_id for node in nodes[:-1]]
        assert all(
            node.turn_id == turn.turn_id and node.instance_id == run.instance_id
            for node in nodes[1:]
        )
        assert [(node.call_id, node.tool_name) for node in events[9:12]] == [("echo-1", "echo")] * 3
        assert core.action_chains.node(agent_id, nodes[3].node_id) == nodes[3]
        assert core.action_chains.branches(other) == (core.action_chains.default_branch(other),)
        with pytest.raises(CoreError, match="分支不存在"):
            core.action_chains.history(other, branch.branch_id)

    with open_core(database, tools={TOOL: echo}) as core:
        assert core.action_chains.branches(agent_id) == (branch,)
        assert core.action_chains.history(agent_id, branch.branch_id) == nodes[::-1]
        run = core.agents.attach_run(agent_id, "second-run")
        core.messages.accept_external(
            "viewer", core.messages.default_target(agent_id), Submission("2", "继续")
        )
        second = await core.run_next(run, Model())
        following = core.action_chains.history(agent_id, branch.branch_id)
        start = next(
            node
            for node in following
            if node.turn_id == second.turn_id and node.kind == "message_adopted"
        )
        assert start.parent_node_id == branch.head_node_id
        assert (
            core.action_chains.events.history(
                agent_id, after=events[1].position, through=events[-1].position
            )
            == events[2:]
        )


async def test_retired_instance_cannot_append_late_tool_return(tmp_path):
    database = tmp_path / "core.sqlite3"
    entered, release = asyncio.Event(), asyncio.Event()

    async def echo(_run, _arguments):
        entered.set()
        await release.wait()
        return "迟到结果"

    class Model:
        async def step(self, _inputs, _tools):
            return ToolCall("echo-1", "echo", {})

    with open_core(database, templates=(AgentTemplate("test"),), tools={TOOL: echo}) as core:
        agent = core.agents.create("甲", "test")
        run = core.agents.attach_run(agent.agent_id, "instance")
        core.abilities.catalog.install(PACKAGE)
        core.abilities.grant(agent.agent_id, TOOL)
        core.abilities.bind(agent.agent_id, "echo", TOOL)
        accepted = core.messages.accept_external(
            "viewer",
            core.messages.default_target(agent.agent_id),
            Submission("1", "等待工具"),
        )
        pending = asyncio.create_task(core.run_next(run, Model()))
        try:
            await asyncio.wait_for(entered.wait(), timeout=3)
            core.agents.detach_run(run)
        finally:
            release.set()
            with pytest.raises(CoreError) as stale:
                await pending
        assert stale.value.code == "STALE_AGENT_RUN"

    with open_core(database) as core:
        (branch,) = core.action_chains.branches(agent.agent_id)
        result = core.messages.delivery(agent.agent_id, accepted.item.delivery.delivery_id)
        assert result.delivery.state == DeliveryState.INTERRUPTED
        nodes = core.action_chains.history(agent.agent_id, branch.branch_id)
        events = core.action_chains.events.history(agent.agent_id)
        assert [e.kind for e in events[-2:]] == ["tool_requested", "turn_interrupted"]
        assert events[-1].error_code == "TURN_INTERRUPTED"
        assert events[-1].base_node_id == events[-2].base_node_id == nodes[0].node_id
        assert nodes[0].kind == "model_replied"
        assert all(node.kind != "tool_returned" for node in nodes)
        assert core.messages.abort(agent.agent_id, result.turn_id) == result
        assert core.action_chains.history(agent.agent_id, branch.branch_id) == nodes
