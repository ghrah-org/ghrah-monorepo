import sqlite3
from contextlib import closing

import pytest
from ghrah.legacy.agents.entity.directory import AgentTemplate
from ghrah.legacy.communication.records import BranchTarget
from ghrah.legacy.core import open_core


def _create(core):
    agent = core.agents.create("节点用户", "worker").agent_id
    branch = core.action_chains.default_branch(agent)
    return agent, branch


def test_hot_high_water_survives_tail_removal_and_root_remains_addressable(tmp_path):
    path = tmp_path / "core.db"
    with open_core(path, templates=(AgentTemplate("worker"),)) as core:
        agent, branch = _create(core)
        root = core.action_chains.node(agent, branch.head_node_id)
        temporary = core.action_chains.nodes.append(
            agent, branch.branch_id, root.node_id, "summary_adopted"
        )
        highest = core.action_chains.node(agent, temporary)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("PRAGMA foreign_keys = ON")
        db.execute("UPDATE action_chain_branches SET head_node_id = ?", (root.node_id,))
        db.execute("DELETE FROM action_chain_nodes WHERE node_id = ?", (temporary,))
    with open_core(path) as core:
        node_id = core.action_chains.nodes.append(
            agent, branch.branch_id, root.node_id, "summary_adopted"
        )
        node = core.action_chains.node(agent, node_id)
        assert node.sequence == highest.sequence + 1
        assert node.node_id == f"node-v1-{node.sequence}"
        assert core.action_chains.history(agent, branch.branch_id) == (
            node,
            root,
        )


def test_origin_write_rolls_back_claim_and_head_together(tmp_path):
    from ghrah.legacy.communication.submission import Submission

    path = tmp_path / "core.db"
    with open_core(path, templates=(AgentTemplate("worker"),)) as core:
        agent, branch = _create(core)
        target = BranchTarget(agent, branch.branch_id)
        pending = core.messages.accept_external("viewer", target, Submission("start", "开始")).item
        run = core.agents.attach_run(agent, "first")
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("""
                CREATE TRIGGER reject_origin BEFORE INSERT ON action_chain_turn_origins
                BEGIN SELECT RAISE(ABORT, 'origin write failed'); END
            """)
        with pytest.raises(sqlite3.IntegrityError, match="origin write failed"):
            core.claim_next(run, 1)
        assert (
            core.messages.delivery(agent, pending.delivery.delivery_id).delivery.state == "pending"
        )
        assert core.action_chains.branches(agent) == (branch,)
        with closing(sqlite3.connect(path)) as db, db:
            assert db.execute("SELECT count(*) FROM action_chain_turn_origins").fetchone() == (0,)
            assert db.execute("SELECT count(*) FROM turns").fetchone() == (0,)
            assert db.execute("SELECT count(*) FROM delivery_consumptions").fetchone() == (0,)
            db.execute("DROP TRIGGER reject_origin")
        claim = core.claim_next(run, 1)
        assert claim.turn.delivery.delivery_id == pending.delivery.delivery_id
        root = core.action_chains.node(agent, branch.head_node_id)
        start = core.action_chains.history(agent, branch.branch_id)[0]
        assert start.sequence == root.sequence + 1
        settled = core.messages.complete(claim, "完成")
        terminal = core.action_chains.history(agent, branch.branch_id)[0]
        assert terminal.kind == "reply_adopted" and terminal.call_id == settled.reply.message_id
        end = core.action_chains.events.history(agent)[-1]
        assert end.kind == "turn_completed" and end.base_node_id == terminal.node_id
        assert (
            end.node_id is None
            and end.batch_id == core.action_chains.events.history(agent)[-2].batch_id
        )
        with closing(sqlite3.connect(path)) as db:
            assert db.execute("SELECT * FROM action_chain_turn_origins").fetchone() == (
                claim.turn.turn_id,
                agent,
                branch.branch_id,
                root.node_id,
            )
