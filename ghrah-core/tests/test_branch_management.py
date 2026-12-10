import sqlite3
from contextlib import closing

import pytest
from ghrah.ability.builtin.core_tools import core_tools
from ghrah.ability.package.library import AbilityLibrary
from ghrah.ability.records import ToolRef
from ghrah.agents.directory import AgentTemplate
from ghrah.communication.records import BranchTarget, DeliveryTarget
from ghrah.communication.submission import Submission
from ghrah.core import open_core
from ghrah.errors import CoreError


class Model:
    supports_conversation = True

    async def step(self, _inputs, _tools):
        return "已完成"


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
