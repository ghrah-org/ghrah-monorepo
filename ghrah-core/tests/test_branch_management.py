import sqlite3
from contextlib import closing

import pytest
from ghrah.ability.builtin.core_tools import core_tools
from ghrah.ability.package.library import AbilityLibrary
from ghrah.ability.records import ToolRef
from ghrah.agents.directory import AgentTemplate
from ghrah.agents.model_usage import MeteredReply, TokenUsage
from ghrah.agents.turn_executor import TurnSignal
from ghrah.agents.turn_state import ToolCall, ToolResult
from ghrah.communication.records import BranchTarget, DeliveryTarget
from ghrah.communication.submission import Submission
from ghrah.core import open_core
from ghrah.errors import CoreError
from test_component_tools import DEFINITION, FIRST, REF, SOURCE, EchoHost


class Model:
    supports_conversation = True

    async def step(self, _inputs, _tools):
        return "已完成"


@pytest.mark.parametrize("sealed", [False, True], ids=("hot", "sealed"))
async def test_reconstructs_settled_prefix_without_replaying_tools_or_counting_later_replies(
    tmp_path,
    sealed,
):
    database = tmp_path / "core.sqlite3"
    host = EchoHost()
    received = []

    class ToolModel:
        managed_tool_calls = supports_tool_calls = supports_conversation = True

        async def step_for_turn(self, inputs, _tools, call_id):
            if isinstance(inputs[-1], ToolResult):
                return MeteredReply(call_id, "test", None, "原轮次结尾", None, TokenUsage(23, 7))
            if inputs[-1].text == "原轮次输入":
                call = ToolCall("receipt", "echo", {"value": "确认结果"}, "执行说明")
                return MeteredReply(call_id, "test", None, None, None, TokenUsage(11, 3), (call,))
            received.extend(inputs)
            return MeteredReply(call_id, "test", None, "新分支结尾", None, TokenUsage(13, 5))

    with (
        open_core(database, templates=(AgentTemplate("test"),)) as core,
        closing(AbilityLibrary(core, None, core_tools)),
    ):
        agent = core.agents.create("甲", "test").agent_id
        (session,) = core.agents.sessions(agent)
        branches = core.action_chains
        main = core.messages.default_target(agent, session.session_id)
        scope = agent, session.session_id, main.branch_id
        core.abilities.grant(agent, ToolRef("ghrah.core", "0.1.0", "conversation"))
        registry = core.abilities.component_tools
        registry.register_definition(SOURCE, DEFINITION)
        registry.admit(FIRST)
        registry.register(FIRST, SOURCE.contract, (REF,), host.execute)
        core.abilities.grant(agent, REF)
        core.abilities.bind(agent, "echo", REF)

        run = core.agents.attach_run(agent, "runner")
        turn = core.messages.accept_external(
            "viewer", main, Submission("source", "原轮次输入")
        ).turn
        claim = core.claim_next(run, 1)
        assert (await core.run_claim(claim, ToolModel(), TurnSignal())).reply.text == "原轮次结尾"
        _, changed = core.contexts.update_branch(
            *scope,
            name=None,
            expected_name=None,
            archive=True,
            room_bound=False,
            default_branch=None,
        )
        assert changed
        nodes = branches.history(*scope)
        requested = next(node for node in nodes if node.kind == "tool_requested")
        returned = next(node for node in nodes if node.kind == "tool_returned")
        model_reply = next(node for node in reversed(nodes) if node.kind == "model_replied")
        if sealed:
            assert core.archives.seal_branch(*scope, "seal-main", keep_recent=0) is not None
            assert branches.nodes.archives.node(session.session_id, returned.node_id) == returned
            assert branches.history(*scope) == nodes
        assert branches.fork_reason(model_reply) is None
        assert branches.fork_reason(requested)
        with pytest.raises(CoreError, match="等待"):
            core.contexts.fork(*scope, requested.node_id, "待执行", "bad", checked=True)
        fork, created = core.contexts.fork(*scope, returned.node_id, "分支", "fork", checked=True)
        assert created
        assert core.contexts.fork(*scope, returned.node_id, "分支", "fork", checked=True) == (
            fork,
            False,
        )
        assert (
            core.usage.visible(agent, session.session_id, fork["head_node_id"], turn.turn_id)[
                "input_tokens"
            ]
            == 11
        )
        assert (
            core.usage.visible(agent, session.session_id, nodes[0].node_id, turn.turn_id)[
                "input_tokens"
            ]
            == 34
        )

    with (
        open_core(database, templates=(AgentTemplate("test"),)) as core,
        closing(AbilityLibrary(core, None, core_tools)),
    ):
        run = core.agents.attach_run(agent, "replacement")
        core.messages.accept_external(
            "viewer", BranchTarget(agent, fork["branch_id"]), Submission("branch", "继续分支")
        )
        claim = core.claim_next(run, 1)
        assert (await core.run_claim(claim, ToolModel(), TurnSignal())).reply.text == "新分支结尾"
        assert len(host.calls) == 1
        assert all(not isinstance(item, (ToolCall, ToolResult)) for item in received)
        assert "原轮次输入" in received[-2].text and "确认结果" in received[-2].text
        assert "执行说明" in received[-2].text and "原轮次结尾" not in received[-2].text
        head = core.action_chains.history(agent, session.session_id, fork["branch_id"])[0].node_id
        assert core.usage.visible(agent, session.session_id, head)["input_tokens"] == 24
        assert core.usage.summary(agent, "all", None)["totals"]["input_tokens"] == 47
        if sealed:
            derived = agent, session.session_id, fork["branch_id"]
            assert core.archives.seal_branch(*derived, "seal-derived", keep_recent=0) is not None
            assert core.usage.visible(agent, session.session_id, head)["input_tokens"] == 24
            child, _ = core.contexts.fork(
                *derived, returned.node_id, "再次派生", "second-fork", checked=True
            )
            assert (
                core.usage.visible(agent, session.session_id, child["head_node_id"])["input_tokens"]
                == 11
            )


async def test_branch_management_preserves_lineage_and_refuses_archived_delivery(tmp_path):
    database = tmp_path / "core.sqlite3"
    with (
        open_core(database, templates=(AgentTemplate("test"),)) as core,
        closing(AbilityLibrary(core, None, core_tools)),
    ):
        agent = core.agents.create("甲", "test").agent_id
        (session,) = core.agents.sessions(agent)
        session_id = session.session_id
        core.abilities.grant(agent, ToolRef("ghrah.core", "0.1.0", "conversation"))
        main = core.messages.default_target(agent, session_id)
        run = core.agents.attach_run(agent, "runner")
        for index in range(2):
            core.messages.accept_external("viewer", main, Submission(str(index), "运行"))
            await core.run_next(run, Model())
        old_history = core.action_chains.history(agent, session_id, main.branch_id)
        earlier_end = [node for node in old_history if node.kind == "turn_completed"][1]
        with pytest.raises(CoreError) as invalid:
            core.contexts.fork(
                agent,
                session_id,
                main.branch_id,
                old_history[-1].node_id,
                "无效",
                "bad",
                terminal_only=True,
            )
        assert invalid.value.code == "INVALID_ARGUMENT"

        fork, changed = core.contexts.fork(
            agent,
            session_id,
            main.branch_id,
            earlier_end.node_id,
            "对照",
            "fork",
            terminal_only=True,
        )
        assert changed and fork["head_node_id"] == earlier_end.node_id
        assert core.contexts.fork(
            agent,
            session_id,
            main.branch_id,
            earlier_end.node_id,
            "对照",
            "fork",
            terminal_only=True,
        ) == (fork, False)
        fork_id = fork["branch_id"]
        assert core.action_chains.history(agent, session_id, fork_id) == tuple(
            node for node in old_history if node.sequence <= earlier_end.sequence
        )

        (visible_turn,) = core.messages.session_turns(
            DeliveryTarget(agent, session_id),
            None,
            before=None,
            limit=20,
            branch_id=fork_id,
        )
        assert visible_turn.turn_id == earlier_end.turn_id

        def edit(branch_id, name=None, previous=None, *, default=None, archive=False):
            return core.contexts.update_branch(
                agent,
                session_id,
                branch_id,
                name=name,
                expected_name=previous,
                archive=archive,
                room_bound=True,
                default_branch=default,
            )

        renamed, changed = edit(main.branch_id, "正式分支", "main")
        assert changed and renamed["is_main"]
        assert core.messages.default_target(agent, session_id) == main
        assert core.action_chains.history(agent, session_id, main.branch_id) == old_history
        with pytest.raises(CoreError) as stale:
            edit(main.branch_id, "重复窗口", "main")
        assert stale.value.code == "BRANCH_CHANGED"
        with pytest.raises(CoreError) as default:
            edit(main.branch_id, archive=True)
        assert default.value.code == "BRANCH_DEFAULT"
        core.messages.accept_external("viewer", main, Submission("queued", "尚待领取"))
        with pytest.raises(CoreError) as busy:
            edit(main.branch_id, default=fork_id, archive=True)
        assert busy.value.code == "CONTEXT_BUSY"
        await core.run_next(run, Model())
        archive, changed = edit(main.branch_id, default=fork_id, archive=True)
        assert changed and archive["archived"]
        assert edit(main.branch_id, default=fork_id, archive=True) == (archive, False)
        with pytest.raises(CoreError) as archived:
            core.messages.accept_external(
                "viewer",
                BranchTarget(agent, main.branch_id),
                Submission("new", "禁止新投递"),
            )
        assert archived.value.code == "BRANCH_ARCHIVED"
        assert not core.messages.accept_external(
            "viewer",
            main,
            Submission("queued", "尚待领取"),
        ).created

    with open_core(database) as core:
        assert (
            core.action_chains.history(agent, session_id, main.branch_id)[0].node_id
            == archive["head_node_id"]
        )
        directory = {branch.branch_id: branch for branch, _ in core.action_chains.directory(agent)}
        assert directory[main.branch_id].archived and directory[main.branch_id].name == "正式分支"
        assert directory[fork_id].head_node_id == earlier_end.node_id


def test_v23_migration_keeps_existing_branch_and_enables_display_edits(tmp_path):
    database = tmp_path / "core.sqlite3"
    with open_core(database, templates=(AgentTemplate("test"),)) as core:
        agent = core.agents.create("历史 Agent", "test").agent_id
        session, _ = core.contexts.create(agent, "历史分支范围", "seed")
        session_id = session["session_id"]
        (prior,) = core.action_chains.branches(agent, session_id)
    with closing(sqlite3.connect(database)) as db, db:
        db.execute("DROP INDEX action_branch_display_name")
        db.execute("ALTER TABLE action_chain_branches DROP COLUMN display_name")
        db.execute("ALTER TABLE action_chain_branches DROP COLUMN archived")
        db.execute("PRAGMA user_version = 23")
    with open_core(database) as core:
        assert core.action_chains.branches(agent, session_id) == (prior,)
        renamed, changed = core.contexts.update_branch(
            agent,
            session_id,
            prior.branch_id,
            name="常用",
            expected_name="main",
            archive=False,
            room_bound=False,
            default_branch=None,
        )
        assert changed and renamed["is_main"] and renamed["head_node_id"] == prior.head_node_id
