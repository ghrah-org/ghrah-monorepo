import sqlite3
from contextlib import closing

import pytest
from ghrah.agents.directory import AgentTemplate
from ghrah.communication.records import DeliveryState, RoomAddress
from ghrah.communication.submission import Submission
from ghrah.core import open_core
from ghrah.persistence.schema import SCHEMA_VERSION

_V4_MESSAGES = """
    CREATE TABLE messages (
        message_id TEXT PRIMARY KEY,
        sender_id TEXT NOT NULL,
        sender_is_agent INTEGER NOT NULL CHECK (sender_is_agent IN (0, 1)),
        sender_session_id TEXT,
        client_request_id TEXT,
        text TEXT NOT NULL,
        kind TEXT NOT NULL CHECK (kind IN ('request', 'notification', 'response')),
        reply_to TEXT UNIQUE REFERENCES messages(message_id),
        FOREIGN KEY (sender_id, sender_session_id) REFERENCES sessions(agent_id, session_id),
        CHECK ((kind = 'response') = (reply_to IS NOT NULL)),
        CHECK (sender_is_agent = (sender_session_id IS NOT NULL)),
        UNIQUE (sender_is_agent, sender_id, client_request_id)
    )
;
    CREATE TABLE deliveries (
        sequence INTEGER PRIMARY KEY,
        delivery_id TEXT NOT NULL UNIQUE,
        message_id TEXT NOT NULL UNIQUE REFERENCES messages(message_id),
        agent_id TEXT NOT NULL,
        session_id TEXT NOT NULL,
        state TEXT NOT NULL CHECK (
            state IN ('pending', 'processing', 'completed', 'failed', 'interrupted')
        ),
        instance_id TEXT,
        error TEXT,
        FOREIGN KEY (agent_id, session_id) REFERENCES sessions(agent_id, session_id),
        FOREIGN KEY (agent_id, instance_id) REFERENCES agent_runs(agent_id, instance_id),
        CHECK (state <> 'processing' OR instance_id IS NOT NULL)
    )
;
    CREATE TABLE turns (
        turn_id TEXT PRIMARY KEY,
        delivery_id TEXT NOT NULL UNIQUE REFERENCES deliveries(delivery_id)
    );
"""


def _legacy_database(path, version: int, *, wrong_reply_session: bool = False):
    with open_core(path, templates=(AgentTemplate("worker"),)) as core:
        agent = core.agents.create("旧 Agent", "worker")
        (session,) = core.agents.sessions(agent.agent_id)
        other = core.agents.create_session(agent.agent_id, "另一会话")
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("PRAGMA foreign_keys = ON")
        _remove_action_chains(db)
        db.executescript(
            "DROP TABLE model_usage; DROP TABLE turns; DROP TABLE deliveries; DROP TABLE messages;"
        )
        db.executescript(_V4_MESSAGES)
        if version < 4:
            db.execute("DROP TABLE project_agent_sources")
        if version < 3:
            db.execute("ALTER TABLE ability_packages DROP COLUMN definition_digest")
        db.execute(f"PRAGMA user_version = {version}")
        for key, message, text in (("first", "input", "旧请求"), ("pending", "next", "待执行")):
            db.execute(
                """INSERT INTO messages
                    (message_id, sender_id, sender_is_agent, client_request_id, text, kind)
                    VALUES (?, 'viewer', 0, ?, ?, 'request')""",
                (message, key, text),
            )
        db.execute(
            """INSERT INTO messages
                (message_id, sender_id, sender_is_agent, sender_session_id, text, kind, reply_to)
                VALUES ('response', ?, 1, ?, '旧回复', 'response', 'input')""",
            (agent.agent_id, (other if wrong_reply_session else session).session_id),
        )
        for seq, delivery, turn, message, state in (
            (8, "old-delivery", "old-turn", "input", "completed"),
            (17, "old-pending", "next-turn", "next", "pending"),
        ):
            db.execute(
                """INSERT INTO deliveries
                    (sequence, delivery_id, message_id, agent_id, session_id, state)
                    VALUES (?, ?, ?, ?, ?, ?)""",
                (seq, delivery, message, agent.agent_id, session.session_id, state),
            )
            db.execute("INSERT INTO turns VALUES (?, ?)", (turn, delivery))
    return agent.agent_id, session.session_id


def _remove_action_chains(db: sqlite3.Connection) -> None:
    db.executescript("""
        DROP TABLE context_checkpoints;
        DROP TABLE context_requests;
        DROP TRIGGER action_chain_settle_turn;
        DROP TABLE action_chain_nodes;
        DROP TABLE action_chain_branches;
    """)


@pytest.mark.parametrize("version", [2, 3, 4])
def test_upgrade_shared_message_schema_preserves_legacy_receipts_and_order(tmp_path, version):
    database = tmp_path / "core.sqlite3"
    agent, session = _legacy_database(database, version)
    with open_core(database) as core:
        first, pending = core.messages.mailbox(agent, session)
        assert (first.turn_id, first.message.message_id, first.delivery.delivery_id) == (
            "old-turn",
            "input",
            "old-delivery",
        )
        assert (first.delivery.sequence, pending.delivery.sequence) == (8, 17)
        assert first.reply.message_id == "response"
        assert first.reply.reply_to == "input"
        assert pending.delivery.state == DeliveryState.PENDING
        seen = core.messages.accept_external(
            "viewer", agent, session, Submission("first", "旧请求")
        )
        assert not seen.created and seen.turn == first
        run = core.agents.attach_run(agent, "migration-run")
        assert core.messages.claim(run).turn.turn_id == pending.turn_id
    with open_core(database) as core:
        assert core.messages.mailbox(agent, session)[0] == first
    with closing(sqlite3.connect(database)) as db:
        assert db.execute("PRAGMA user_version").fetchone() == (SCHEMA_VERSION,)
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
        assert db.execute(
            "SELECT reply_message_id FROM deliveries WHERE sequence = 8"
        ).fetchone() == ("response",)


def test_failed_upgrade_preserves_version_old_rows_and_schema(tmp_path):
    database = tmp_path / "core.sqlite3"
    _legacy_database(database, 4, wrong_reply_session=True)
    with pytest.raises(sqlite3.IntegrityError), open_core(database):
        pytest.fail("旧回复无法关联到投递所属会话")
    with closing(sqlite3.connect(database)) as db:
        assert db.execute("PRAGMA user_version").fetchone() == (4,)
        assert db.execute(
            "SELECT reply_to FROM messages WHERE message_id = 'response'"
        ).fetchone() == ("input",)
        assert db.execute(
            "SELECT delivery_id FROM turns WHERE turn_id = 'old-turn'"
        ).fetchone() == ("old-delivery",)
        assert db.execute("SELECT name FROM sqlite_schema WHERE name LIKE '%_new'").fetchall() == []


def test_v5_room_delivery_upgrade_keeps_reply_and_leaves_unknown_times_empty(tmp_path):
    database = tmp_path / "core.sqlite3"
    agent, session = _legacy_database(database, 4)
    with open_core(database):
        pass
    with closing(sqlite3.connect(database)) as db, db:
        _remove_action_chains(db)
        db.execute("DROP TABLE model_usage")
        db.execute("DROP INDEX room_message_scope")
        db.execute("ALTER TABLE messages DROP COLUMN blocks")
        for column in ("submitted_at", "started_at", "finished_at"):
            db.execute(f"ALTER TABLE deliveries DROP COLUMN {column}")
        db.execute(
            "UPDATE messages SET project_id = 'project', room_id = 'room' WHERE kind = 'request'"
        )
        db.execute("PRAGMA user_version = 5")

    room = RoomAddress("project", "room")
    with open_core(database) as core:
        pending, completed = core.messages.room_turns(room)
        assert (pending.turn_id, completed.turn_id) == ("next-turn", "old-turn")
        assert completed.reply.message_id == "response"
        assert completed.delivery.submitted_at is None
        assert completed.delivery.started_at is None
        assert completed.delivery.finished_at is None
        assert core.messages.room_turns(room, before=pending.delivery.sequence, limit=1) == (
            completed,
        )
        assert core.messages.room_turns(RoomAddress("different-project", "room")) == ()
        run = core.agents.attach_run(agent, "room-migration")
        claim = core.messages.claim(run)
        assert claim.turn.turn_id == pending.turn_id
        assert claim.turn.delivery.started_at
        result = core.messages.complete(claim, "新的回复")
        assert result.delivery.finished_at
    with open_core(database) as core:
        persisted = core.messages.room_turns(room, limit=1)
        assert persisted == (result,)


def test_v8_upgrade_preserves_turn_history_and_starts_chain_on_new_execution(tmp_path):
    database = tmp_path / "core.sqlite3"
    with open_core(database, templates=(AgentTemplate("worker"),)) as core:
        agent = core.agents.create("已有 Agent", "worker")
        (session,) = core.agents.sessions(agent.agent_id)
        run = core.agents.attach_run(agent.agent_id, "old-run")
        core.messages.accept_external(
            "viewer", agent.agent_id, session.session_id, Submission("old", "旧请求")
        )
        old_turn = core.messages.complete(core.messages.claim(run), "旧回复")
    with closing(sqlite3.connect(database)) as db, db:
        _remove_action_chains(db)
        db.execute("PRAGMA user_version = 8")

    with open_core(database) as core:
        assert core.messages.mailbox(agent.agent_id, session.session_id) == (old_turn,)
        assert core.action_chains.branches(agent.agent_id, session.session_id) == ()
        run = core.agents.attach_run(agent.agent_id, "new-run")
        core.messages.accept_external(
            "viewer", agent.agent_id, session.session_id, Submission("new", "新请求")
        )
        claim = core.messages.claim(run)
        failed = core.messages.fail(claim, "MODEL_FAILED")
        (branch,) = core.action_chains.branches(agent.agent_id, session.session_id)
        nodes = core.action_chains.history(agent.agent_id, session.session_id, branch.branch_id)
        assert [node.kind for node in nodes] == ["turn_failed", "turn_started", "root"]
        assert nodes[0].turn_id == failed.turn_id and nodes[0].error_code == "MODEL_FAILED"


def test_v9_upgrade_preserves_chain_identity_and_enables_context_writes(tmp_path):
    database = tmp_path / "core.sqlite3"
    with open_core(database, templates=(AgentTemplate("worker"),)) as core:
        agent = core.agents.create("已有链的 Agent", "worker").agent_id
        (session,) = core.agents.sessions(agent)
        run = core.agents.attach_run(agent, "old-run")
        core.messages.accept_external(
            "viewer", agent, session.session_id, Submission("old", "旧请求")
        )
        core.messages.complete(core.messages.claim(run), "旧回复")
        branches = core.action_chains.branches(agent, session.session_id)
        history = core.action_chains.history(agent, session.session_id, branches[0].branch_id)
    with closing(sqlite3.connect(database)) as db, db:
        db.executescript("DROP TABLE context_checkpoints; DROP TABLE context_requests;")
        db.execute("PRAGMA user_version = 9")

    with open_core(database) as core:
        assert core.action_chains.branches(agent, session.session_id) == branches
        assert (
            core.action_chains.history(agent, session.session_id, branches[0].branch_id) == history
        )
        context, changed = core.contexts.create(agent, "独立上下文", "new-context")
        assert changed and context["session_id"] != session.session_id
    with closing(sqlite3.connect(database)) as db:
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
