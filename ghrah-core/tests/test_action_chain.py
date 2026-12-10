import asyncio
from contextlib import closing

import pytest
from ghrah.ability.builtin.core_tools import core_tools
from ghrah.ability.package.library import AbilityLibrary
from ghrah.ability.records import AbilityPackage, ToolRef, ToolSpec
from ghrah.agents.directory import AgentTemplate
from ghrah.agents.turn_executor import ToolCall, ToolResult
from ghrah.communication.records import DeliveryState
from ghrah.communication.submission import Submission
from ghrah.core import open_core
from ghrah.errors import CoreError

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
        (session,) = core.agents.sessions(agent_id)
        session_id = session.session_id
        empty_session = core.agents.create_session(agent_id, "第二个会话").session_id
        other = core.agents.create("乙", "test").agent_id
        core.abilities.catalog.install(PACKAGE)
        core.abilities.grant(agent_id, TOOL)
        core.abilities.bind(agent_id, "echo", TOOL)
        core.abilities.grant(agent_id, ToolRef("ghrah.core", "0.1.0", "conversation"))
        run = core.agents.attach_run(agent_id, "first-run")
        accepted = core.messages.accept_external(
            "viewer", core.messages.default_target(agent_id, session_id), Submission("1", "运行")
        )
        assert core.action_chains.branches(agent_id, session_id) == ()

        turn = await core.run_next(run, Model())
        assert turn.reply.text == "已完成"
        assert turn.turn_id == accepted.turn.turn_id
        (branch,) = core.action_chains.branches(agent_id, session_id)
        assert branch.name == "main"
        newest = core.action_chains.history(agent_id, session_id, branch.branch_id, limit=3)
        older = core.action_chains.history(
            agent_id, session_id, branch.branch_id, before=newest[-1].sequence
        )
        nodes = tuple(reversed(newest + older))
        assert [node.kind for node in nodes] == [
            "root",
            "turn_started",
            "model_requested",
            "model_replied",
            "tool_requested",
            "tool_returned",
            "model_requested",
            "model_replied",
            "turn_completed",
        ]
        assert nodes[0].parent_node_id is None and nodes[0].turn_id is None
        assert nodes[-1].node_id == branch.head_node_id
        assert [node.parent_node_id for node in nodes[1:]] == [node.node_id for node in nodes[:-1]]
        assert all(
            node.turn_id == turn.turn_id and node.instance_id == run.instance_id
            for node in nodes[1:]
        )
        assert [(node.call_id, node.tool_name) for node in nodes[4:6]] == [("echo-1", "echo")] * 2
        assert core.action_chains.node(agent_id, session_id, nodes[5].node_id) == nodes[5]
        assert core.action_chains.branches(agent_id, empty_session) == ()
        with pytest.raises(CoreError, match="分支不存在"):
            core.action_chains.history(agent_id, empty_session, branch.branch_id)
        with pytest.raises(CoreError, match="会话不存在"):
            core.action_chains.branches(other, session_id)

    with open_core(database, tools={TOOL: echo}) as core:
        assert core.action_chains.branches(agent_id, session_id) == (branch,)
        assert core.action_chains.history(agent_id, session_id, branch.branch_id) == nodes[::-1]
        run = core.agents.attach_run(agent_id, "second-run")
        core.messages.accept_external(
            "viewer", core.messages.default_target(agent_id, session_id), Submission("2", "继续")
        )
        second = await core.run_next(run, Model())
        following = core.action_chains.history(agent_id, session_id, branch.branch_id)
        start = next(
            node
            for node in following
            if node.turn_id == second.turn_id and node.kind == "turn_started"
        )
        assert start.parent_node_id == branch.head_node_id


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
        (session,) = core.agents.sessions(agent.agent_id)
        run = core.agents.attach_run(agent.agent_id, "instance")
        core.abilities.catalog.install(PACKAGE)
        core.abilities.grant(agent.agent_id, TOOL)
        core.abilities.bind(agent.agent_id, "echo", TOOL)
        accepted = core.messages.accept_external(
            "viewer",
            core.messages.default_target(agent.agent_id, session.session_id),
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
        (branch,) = core.action_chains.branches(agent.agent_id, session.session_id)
        result = core.messages.turn(agent.agent_id, accepted.turn.turn_id)
        assert result.delivery.state == DeliveryState.INTERRUPTED
        nodes = core.action_chains.history(agent.agent_id, session.session_id, branch.branch_id)
        assert [node.kind for node in nodes[:2]] == ["turn_interrupted", "tool_requested"]
        assert nodes[0].error_code == "TURN_INTERRUPTED"
        assert all(node.kind != "tool_returned" for node in nodes)
        assert core.messages.abort(agent.agent_id, result.turn_id) == result
        assert (
            core.action_chains.history(agent.agent_id, session.session_id, branch.branch_id)
            == nodes
        )
