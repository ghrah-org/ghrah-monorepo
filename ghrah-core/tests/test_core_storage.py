import sqlite3
import subprocess
import sys
from contextlib import closing

import pytest
from ghrah.legacy.agents.entity.directory import AgentTemplate
from ghrah.legacy.communication.records import DeliveryState
from ghrah.legacy.communication.submission import Submission
from ghrah.legacy.core import open_core
from ghrah.legacy.persistence.schema import SCHEMA_VERSION


def test_reject_unknown_database_without_changing_its_ownership(tmp_path):
    database = tmp_path / "foreign.sqlite3"
    with closing(sqlite3.connect(database)) as db:
        db.execute("CREATE TABLE other (name TEXT)")
    with pytest.raises(ValueError, match="版本不兼容"), open_core(database):
        pytest.fail("未识别数据库被打开")
    with closing(sqlite3.connect(database)) as db:
        assert db.execute("PRAGMA application_id").fetchone() == (0,)
        assert db.execute("SELECT name FROM sqlite_schema").fetchall() == [("other",)]


def test_current_schema_has_one_agent_root_and_agent_branch_foreign_keys(tmp_path):
    database = tmp_path / "core.sqlite3"
    with open_core(database, templates=(AgentTemplate("worker"),)) as core:
        a = core.agents.create("甲", "worker").agent_id
        b = core.agents.create("乙", "worker").agent_id
        default = core.action_chains.default_branch(a)
        other = core.action_chains.default_branch(b)
        side, _ = core.contexts.create_branch(a, "旁支", "create-side")
        assert side["base_node_id"] == default.head_node_id
        turn = core.messages.accept_external(
            "viewer", core.messages.default_target(a), Submission("queued", "问题")
        ).item
    with closing(sqlite3.connect(database)) as db, db:
        db.execute("PRAGMA foreign_keys=ON")
        assert db.execute("PRAGMA user_version").fetchone() == (SCHEMA_VERSION,)
        assert (
            db.execute(
                "SELECT name FROM sqlite_schema WHERE lower(sql) LIKE '%session%'"
            ).fetchall()
            == []
        )
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
        assert set(
            db.execute("SELECT agent_id, branch_id FROM action_chain_nodes WHERE kind = 'root'")
        ) == {(a, default.branch_id), (b, other.branch_id)}
        assert {
            row[1] for row in db.execute("PRAGMA table_info(action_chain_branches)")
        }.isdisjoint({"project_id", "room_id", "room_default"})
        with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
            db.execute(
                "UPDATE deliveries SET agent_id = ? WHERE delivery_id = ?",
                (b, turn.delivery.delivery_id),
            )
    with open_core(database) as core:
        assert (
            core.messages.delivery(a, turn.delivery.delivery_id).delivery.branch_id
            == default.branch_id
        )
        assert core.action_chains.history(a, side["branch_id"])[-1].node_id == default.head_node_id


def test_open_core_recovers_a_previous_owner_that_exited_without_cleanup(tmp_path):
    database = tmp_path / "core.sqlite3"
    with open_core(database, templates=(AgentTemplate("worker"),)) as core:
        agent = core.agents.create("甲", "worker")
        for key in ("claimed", "queued"):
            core.messages.accept_external(
                "room",
                core.messages.default_target(agent.agent_id),
                Submission(key, "问题"),
            )

    subprocess.run(
        [
            sys.executable,
            "-c",
            """
import os
import sys
from pathlib import Path
from ghrah.legacy.core import open_core

with open_core(Path(sys.argv[1])) as core:
    run = core.agents.attach_run(sys.argv[2], "crashed-run")
    assert core.messages.claim(run).turn.message.client_request_id == "claimed"
    os._exit(0)
""",
            str(database),
            agent.agent_id,
        ],
        check=True,
        timeout=10,
    )
    with open_core(database) as core:
        assert core.agents.get(agent.agent_id).instance_id is None
        interrupted, pending = core.messages.branch_mailbox(
            core.messages.default_target(agent.agent_id)
        )
        assert interrupted.delivery.state == DeliveryState.INTERRUPTED
        assert interrupted.delivery.error == "TURN_INTERRUPTED"
        assert pending.delivery.state == DeliveryState.PENDING
        run = core.agents.attach_run(agent.agent_id, "replacement")
        assert core.messages.claim(run).turn.delivery.delivery_id == pending.delivery.delivery_id
