import sqlite3
from contextlib import closing
from dataclasses import replace

import pytest
from ghrah.agents.directory import AgentTemplate
from ghrah.agents.model_usage import MeteredReply, TokenUsage
from ghrah.communication.records import (
    BranchTarget,
    DeliveryState,
    MessageKind,
    RoomAddress,
    RoomTarget,
)
from ghrah.communication.submission import Submission
from ghrah.core import open_core
from ghrah.persistence.action_chain_schema import ACTION_CHAIN_CHECK_TURN, ACTION_CHAIN_SETTLE_TURN
from ghrah.persistence.message_schema import _INDEXES, _delivery_table, _message_table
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
        DROP TRIGGER IF EXISTS action_chain_settle_turn;
        DROP TABLE action_chain_nodes;
        DROP TABLE action_chain_branches;
    """)


def _use_v10_message_tables(db: sqlite3.Connection) -> None:
    db.execute("DROP TRIGGER IF EXISTS action_chain_check_turn")
    db.execute("DROP TRIGGER IF EXISTS action_chain_settle_turn")
    db.execute(_message_table("messages_old", branch_routes=False))
    db.execute(_delivery_table("deliveries_old", "messages_old", branch_routes=False))
    db.execute("""
        INSERT INTO messages_old
        SELECT message_id, sender_id, sender_is_agent, sender_session_id, client_request_id,
               text, blocks, kind, reply_to, project_id, room_id FROM messages
    """)
    db.execute("""
        INSERT INTO deliveries_old
        SELECT sequence, delivery_id, message_id, agent_id, session_id, state, instance_id,
               error, reply_message_id, submitted_at, started_at, finished_at FROM deliveries
    """)
    db.execute("DROP TABLE deliveries")
    db.execute("DROP TABLE messages")
    db.execute("ALTER TABLE messages_old RENAME TO messages")
    db.execute("ALTER TABLE deliveries_old RENAME TO deliveries")
    for statement in _INDEXES:
        db.execute(statement)
    db.execute(ACTION_CHAIN_CHECK_TURN.replace("AND d.branch_id = NEW.branch_id ", ""))
    db.execute(ACTION_CHAIN_SETTLE_TURN)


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
        _use_v10_message_tables(db)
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
        _use_v10_message_tables(db)
        _remove_action_chains(db)
        db.execute("PRAGMA user_version = 8")

    with open_core(database) as core:
        target = core.messages.default_target(agent.agent_id, session.session_id)
        migrated = replace(
            old_turn,
            delivery=replace(old_turn.delivery, branch_id=target.branch_id),
            reply=replace(old_turn.reply, sender_branch_id=target.branch_id),
        )
        assert core.messages.branch_mailbox(target) == (migrated,)
        assert core.action_chains.branches(agent.agent_id, session.session_id) == ()
        run = core.agents.attach_run(agent.agent_id, "new-run")
        core.messages.accept_external(
            "viewer", agent.agent_id, session.session_id, Submission("new", "新请求")
        )
        claim = core.messages.claim(run)
        assert [message.text for message in core.messages.context(claim)] == ["旧请求", "旧回复"]
        failed = core.messages.fail(claim, "MODEL_FAILED")
        (branch,) = core.action_chains.branches(agent.agent_id, session.session_id)
        nodes = core.action_chains.history(agent.agent_id, session.session_id, branch.branch_id)
        assert [node.kind for node in nodes] == ["turn_failed", "turn_started", "root"]
        assert nodes[0].turn_id == failed.turn_id and nodes[0].error_code == "MODEL_FAILED"
        fork, _ = core.contexts.fork(
            agent.agent_id,
            session.session_id,
            branch.branch_id,
            nodes[-1].node_id,
            "旧根分支",
            "fork",
        )
        core.messages.accept_external_many(
            "viewer",
            (BranchTarget(agent.agent_id, fork["branch_id"]),),
            Submission("fork-turn", "派生"),
        )
        assert [message.text for message in core.messages.context(core.messages.claim(run))] == [
            "旧请求",
            "旧回复",
        ]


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
        _use_v10_message_tables(db)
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


def test_v10_branch_migration_preserves_history_pending_order_and_replay(tmp_path):
    database = tmp_path / "core.sqlite3"
    with open_core(database, templates=(AgentTemplate("worker"),)) as core:
        agent = core.agents.create("迁移目标", "worker").agent_id
        (session,) = core.agents.sessions(agent)
        pending_only = core.agents.create_session(agent, "尚未领取").session_id
        dormant = core.agents.create_session(agent, "没有投递").session_id
        sender = core.agents.create("旧发信者", "worker").agent_id
        (sender_session,) = core.agents.sessions(sender)
        run = core.agents.attach_run(agent, "old-run")
        origin = core.agents.attach_run(sender, "old-origin")
        old_input = Submission("original", "旧消息")
        core.messages.accept_external("viewer", agent, session.session_id, old_input)
        claim = core.messages.claim(run)
        core.usage.record(
            claim, MeteredReply("old-call", "test", "model", "旧回复", None, TokenUsage(4, 2))
        )
        old = core.messages.complete(claim, "旧回复")
        (main,) = core.action_chains.branches(agent, session.session_id)
        nodes = core.action_chains.history(agent, session.session_id, main.branch_id)
        branch, _ = core.contexts.fork(
            agent,
            session.session_id,
            main.branch_id,
            nodes[-1].node_id,
            "保留分支",
            "historic-fork",
        )
        pending_input = Submission("pending", "先到的排队请求")
        pending = core.messages.accept_external("viewer", agent, pending_only, pending_input).turn
        notice = Submission("old-notice", "接着到达的通知")
        outbound = core.messages.send(
            origin,
            sender_session.session_id,
            agent,
            session.session_id,
            notice,
            kind=MessageKind.NOTIFICATION,
        ).turn

    with closing(sqlite3.connect(database)) as db, db:
        _use_v10_message_tables(db)
        # v10 对只有待处理投递的会话、只发送过的会话都还没有分支。
        db.execute("DELETE FROM action_chain_branches WHERE head_node_id IS NULL")
        db.execute(
            "INSERT INTO context_checkpoints VALUES (?, NULL, NULL, ?, ?)",
            (session.session_id, old.delivery.sequence, "旧摘要"),
        )
        db.execute("PRAGMA user_version = 10")
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []

    with open_core(database) as core:
        target = core.messages.default_target(agent, session.session_id)
        target_pending = core.messages.default_target(agent, pending_only)
        target_dormant = core.messages.default_target(agent, dormant)
        sender_target = core.messages.default_target(sender, sender_session.session_id)
        assert target == BranchTarget(agent, main.branch_id)
        assert core.action_chains.history(agent, session.session_id, main.branch_id) == nodes
        assert any(
            item.branch_id == branch["branch_id"]
            for item in core.action_chains.branches(agent, session.session_id)
        )
        assert core.messages.branch_mailbox(target)[0] == old
        assert core.usage.summary(agent, "all", None)["totals"]["input_tokens"] == 4
        assert core.messages.branch_mailbox(target_pending) == (
            replace(
                pending, delivery=replace(pending.delivery, branch_id=target_pending.branch_id)
            ),
        )
        assert core.messages.branch_mailbox(target_dormant) == ()
        replay = core.messages.accept_external_many("viewer", (target,), old_input)
        assert not replay.created and replay.turns == (old,)
        run = core.agents.attach_run(agent, "restored")
        first = core.messages.claim(run)
        assert first.turn.turn_id == pending.turn_id
        assert first.turn.delivery.branch_id == target_pending.branch_id
        assert core.messages.claim(run) is None
        completed = core.messages.complete(first, "执行了旧队列")
        second = core.messages.claim(run)
        assert second.turn.turn_id == outbound.turn_id
        assert second.turn.message.sender_branch_id == sender_target.branch_id
        assert [message.text for message in core.messages.context(second)] == [
            "此前对话摘要：\n旧摘要"
        ]
        sent = core.messages.complete(second)

    with open_core(database) as core:
        assert core.messages.default_target(agent, dormant) == target_dormant
        assert core.messages.default_target(sender, sender_session.session_id) == sender_target
        replay = core.messages.accept_external_many("viewer", (target_pending,), pending_input)
        assert not replay.created and replay.turns == (completed,)
        origin = core.agents.attach_run(sender, "restored-origin")
        replay = core.messages.send(
            origin,
            sender_session.session_id,
            agent,
            session.session_id,
            notice,
            kind=MessageKind.NOTIFICATION,
        )
        assert not replay.created and replay.turn == sent
    with closing(sqlite3.connect(database)) as db:
        assert db.execute("PRAGMA user_version").fetchone() == (SCHEMA_VERSION,)
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []


def test_invalid_v10_references_roll_back_branch_migration(tmp_path):
    database = tmp_path / "core.sqlite3"
    with open_core(database, templates=(AgentTemplate("worker"),)) as core:
        agent = core.agents.create("已有 Agent", "worker").agent_id
        (session,) = core.agents.sessions(agent)
        orphaned = core.agents.create_session(agent, "未使用").session_id
        run = core.agents.attach_run(agent, "run")
        core.messages.accept_external(
            "viewer", agent, session.session_id, Submission("legacy", "旧消息")
        )
        old = core.messages.complete(core.messages.claim(run), "旧回复")

    with closing(sqlite3.connect(database)) as db, db:
        _use_v10_message_tables(db)
        db.execute(
            "UPDATE messages SET sender_session_id = ? WHERE message_id = ?",
            (orphaned, old.reply.message_id),
        )
        db.execute("PRAGMA user_version = 10")
    with pytest.raises(sqlite3.IntegrityError, match="分支投递迁移后存在无效引用"):
        with open_core(database):
            pytest.fail("含错误旧回复引用的库不应完成升级")
    with closing(sqlite3.connect(database)) as db:
        assert db.execute("PRAGMA user_version").fetchone() == (10,)
        assert db.execute("SELECT delivery_id FROM turns").fetchone() == (old.delivery.delivery_id,)
        assert db.execute(
            "SELECT sender_session_id FROM messages WHERE message_id = ?", (old.reply.message_id,)
        ).fetchone() == (orphaned,)
        assert (
            db.execute(
                "SELECT branch_id FROM action_chain_branches WHERE session_id = ?", (orphaned,)
            ).fetchone()
            is None
        )
        assert db.execute("SELECT name FROM sqlite_schema WHERE name LIKE '%_new'").fetchall() == []


def test_v11_room_receipt_replays_original_branch_after_upgrade(tmp_path):
    database = tmp_path / "core.sqlite3"
    room = RoomAddress("project", "room")
    request = Submission("room-request", "已有消息")
    with open_core(database, templates=(AgentTemplate("worker"),)) as core:
        agent = core.agents.create("已有 Agent", "worker").agent_id
        session, _ = core.contexts.create(agent, "现有上下文", "create")
        (main,) = core.action_chains.branches(agent, session["session_id"])
        first = core.messages.accept_external_many(
            "viewer", (RoomTarget(agent, main.session_id, None),), request, room=room
        )
        fork, _ = core.contexts.fork(
            agent, main.session_id, main.branch_id, main.head_node_id, "新默认分支", "fork"
        )
    with closing(sqlite3.connect(database)) as db, db:
        db.execute("ALTER TABLE messages DROP COLUMN room_explicit_target")
        db.execute("PRAGMA user_version = 11")
    with open_core(database) as core:
        replay = core.messages.accept_external_many(
            "viewer", (RoomTarget(agent, main.session_id, fork["branch_id"]),), request, room=room
        )
        assert not replay.created and replay.turns == first.turns
