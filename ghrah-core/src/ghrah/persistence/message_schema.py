"""消息、投递和轮次的 SQLite 结构与一对多关系迁移。"""

import sqlite3

_MESSAGE_TABLE = """
CREATE TABLE {messages} (
    message_id TEXT PRIMARY KEY,
    sender_id TEXT NOT NULL,
    sender_is_agent INTEGER NOT NULL CHECK (sender_is_agent IN (0, 1)),
    sender_session_id TEXT,
{branch_columns}    client_request_id TEXT,
    text TEXT NOT NULL,
    blocks TEXT NOT NULL DEFAULT '[]',
    kind TEXT NOT NULL CHECK (kind IN ('request', 'notification', 'response')),
    reply_to TEXT REFERENCES {messages}(message_id),
    project_id TEXT,
    room_id TEXT,
    FOREIGN KEY (sender_id, sender_session_id) REFERENCES sessions(agent_id, session_id),
{branch_constraints}    CHECK ((kind = 'response') = (reply_to IS NOT NULL)),
    CHECK (sender_is_agent = (sender_session_id IS NOT NULL)),
    CHECK ((project_id IS NULL) = (room_id IS NULL)),
    UNIQUE (sender_is_agent, sender_id, client_request_id),
    UNIQUE (message_id, reply_to, sender_id, sender_session_id{reply_branch})
)
"""
_DELIVERY_TABLE = """
CREATE TABLE {deliveries} (
    sequence INTEGER PRIMARY KEY,
    delivery_id TEXT NOT NULL UNIQUE,
    message_id TEXT NOT NULL REFERENCES {messages}(message_id),
    agent_id TEXT NOT NULL,
    session_id TEXT NOT NULL,
{branch_columns}    state TEXT NOT NULL CHECK (
        state IN ('pending', 'processing', 'completed', 'failed', 'interrupted'{control_states})
    ),
    instance_id TEXT,
    error TEXT,
    reply_message_id TEXT UNIQUE,
    submitted_at TEXT,
    started_at TEXT,
    finished_at TEXT,
{control_columns}    UNIQUE (message_id, {target_keys}),
{branch_constraints}    FOREIGN KEY (agent_id, session_id)
        REFERENCES sessions(agent_id, session_id),
    FOREIGN KEY (agent_id, instance_id) REFERENCES agent_runs(agent_id, instance_id),
    FOREIGN KEY (reply_message_id, message_id, agent_id, session_id{reply_branch})
        REFERENCES {messages}(message_id, reply_to, sender_id, sender_session_id{sender_branch}),
    CHECK (state <> 'processing' OR instance_id IS NOT NULL),
    CHECK (reply_message_id IS NULL OR state = 'completed')
)
"""
_TURNS = """
CREATE TABLE {turns} (
    turn_id TEXT PRIMARY KEY,
    delivery_id TEXT NOT NULL UNIQUE REFERENCES {deliveries}(delivery_id)
)
"""
ROOM_MESSAGE_INDEX = "CREATE INDEX room_message_scope ON messages (project_id, room_id)"
_INDEXES = (
    ROOM_MESSAGE_INDEX,
    "CREATE INDEX agent_delivery_queue ON deliveries (agent_id, state, sequence)",
    "CREATE INDEX session_delivery_order ON deliveries (agent_id, session_id, sequence)",
    "CREATE UNIQUE INDEX processing_delivery ON deliveries (agent_id) WHERE state = 'processing'",
)


def _message_table(messages: str, *, branch_routes: bool) -> str:
    return _MESSAGE_TABLE.format(
        messages=messages,
        branch_columns=(
            "    sender_branch_id TEXT,\n    sender_turn_id TEXT REFERENCES turns(turn_id),\n"
            if branch_routes
            else ""
        ),
        branch_constraints=(
            """    FOREIGN KEY (sender_session_id, sender_branch_id)
        REFERENCES action_chain_branches(session_id, branch_id),
    CHECK (sender_is_agent = (sender_branch_id IS NOT NULL)),
    CHECK (sender_is_agent OR sender_turn_id IS NULL),
"""
            if branch_routes
            else ""
        ),
        reply_branch=", sender_branch_id" if branch_routes else "",
    )


def _delivery_table(
    deliveries: str, messages: str, *, branch_routes: bool, controlled: bool = False
) -> str:
    return _DELIVERY_TABLE.format(
        deliveries=deliveries,
        messages=messages,
        branch_columns="    branch_id TEXT NOT NULL,\n" if branch_routes else "",
        branch_constraints=(
            "    FOREIGN KEY (session_id, branch_id)"
            " REFERENCES action_chain_branches(session_id, branch_id),\n"
            if branch_routes
            else ""
        ),
        target_keys="branch_id" if branch_routes else "agent_id, session_id",
        reply_branch=", branch_id" if branch_routes else "",
        sender_branch=", sender_branch_id" if branch_routes else "",
        control_states=", 'paused', 'resume_queued'" if controlled else "",
        control_columns=(
            "    execution_generation INTEGER NOT NULL DEFAULT 0 "
            "CHECK (execution_generation >= 0),\n"
            "    exclusive INTEGER NOT NULL DEFAULT 1 CHECK (exclusive IN (0, 1)),\n"
            if controlled
            else ""
        ),
    )


ROOM_ROUTE_UPGRADE = """
ALTER TABLE messages ADD COLUMN room_explicit_target INTEGER NOT NULL DEFAULT 0
    CHECK (room_explicit_target IN (0, 1))
"""

_BRANCH_INDEX = "CREATE INDEX branch_delivery_order ON deliveries (branch_id, sequence)"
_CONTROL_INDEXES = (
    *_INDEXES[1:3],
    _BRANCH_INDEX,
    "CREATE UNIQUE INDEX processing_delivery ON deliveries (agent_id, branch_id) "
    "WHERE state = 'processing'",
)
MESSAGE_SCHEMA = (
    _message_table("messages", branch_routes=True),
    _delivery_table("deliveries", "messages", branch_routes=True, controlled=True),
    _TURNS.format(deliveries="deliveries", turns="turns"),
    ROOM_MESSAGE_INDEX,
    *_CONTROL_INDEXES,
    ROOM_ROUTE_UPGRADE,
)


def upgrade_controlled_deliveries(db: sqlite3.Connection) -> None:
    """保留原投递事实，持久化暂停状态并将领取互斥下移到分支。"""
    db.execute(_delivery_table("deliveries_new", "messages", branch_routes=True, controlled=True))
    columns = (
        "sequence, delivery_id, message_id, agent_id, session_id, branch_id, state, instance_id, "
        "error, reply_message_id, submitted_at, started_at, finished_at, execution_generation"
    )
    db.execute(f"INSERT INTO deliveries_new ({columns}) SELECT {columns} FROM deliveries")
    db.execute("DROP TABLE deliveries")
    db.execute("ALTER TABLE deliveries_new RENAME TO deliveries")
    for statement in _CONTROL_INDEXES:
        db.execute(statement)


def migrate_message_deliveries(db: sqlite3.Connection) -> None:
    """在调用方事务内逐行保留旧标识，并将旧回复回填到投递。"""
    db.execute(_message_table("messages_new", branch_routes=False))
    db.execute(_delivery_table("deliveries_new", "messages_new", branch_routes=False))
    db.execute(_TURNS.format(deliveries="deliveries_new", turns="turns_new"))
    db.execute("""
        INSERT INTO messages_new (message_id, sender_id, sender_is_agent, sender_session_id,
                                 client_request_id, text, kind, reply_to)
        SELECT message_id, sender_id, sender_is_agent, sender_session_id,
               client_request_id, text, kind, reply_to
        FROM messages
    """)
    db.execute("""
        INSERT INTO deliveries_new (sequence, delivery_id, message_id, agent_id, session_id,
                                   state, instance_id, error, reply_message_id)
        SELECT d.sequence, d.delivery_id, d.message_id, d.agent_id, d.session_id,
               d.state, d.instance_id, d.error, r.message_id
        FROM deliveries d LEFT JOIN messages r ON r.reply_to = d.message_id
    """)
    db.execute("INSERT INTO turns_new SELECT turn_id, delivery_id FROM turns")
    for table in ("turns", "deliveries", "messages"):
        db.execute(f"DROP TABLE {table}")
    for table in ("messages", "deliveries", "turns"):
        db.execute(f"ALTER TABLE {table}_new RENAME TO {table}")
    for index in _INDEXES:
        db.execute(index)
    if db.execute("PRAGMA foreign_key_check").fetchone() is not None:
        raise sqlite3.IntegrityError("消息投递迁移后存在无效引用")


def migrate_branch_delivery(db: sqlite3.Connection) -> None:
    """保留原轮次及回执，给投递和 Agent 消息回填稳定的主分支。"""
    # 此处只替换消息与投递表，轮次、节点和计量继续引用原标识。
    db.execute("""
        INSERT INTO action_chain_branches (session_id, branch_id, name)
        SELECT session_id, lower(hex(randomblob(16))), 'main' FROM sessions WHERE 1
        ON CONFLICT(session_id, name) DO NOTHING
    """)
    db.execute(_message_table("messages_new", branch_routes=True))
    db.execute(_delivery_table("deliveries_new", "messages_new", branch_routes=True))
    db.execute("""
        INSERT INTO messages_new (
            message_id, sender_id, sender_is_agent, sender_session_id, sender_branch_id,
            sender_turn_id, client_request_id, text, blocks, kind, reply_to, project_id, room_id
        )
        SELECT m.message_id, m.sender_id, m.sender_is_agent, m.sender_session_id, b.branch_id,
               t.turn_id, m.client_request_id, m.text, m.blocks, m.kind, m.reply_to,
               m.project_id, m.room_id
        FROM messages m
        LEFT JOIN action_chain_branches b ON b.session_id = m.sender_session_id AND b.name = 'main'
        LEFT JOIN deliveries d ON d.reply_message_id = m.message_id
        LEFT JOIN turns t ON t.delivery_id = d.delivery_id
    """)
    db.execute("""
        INSERT INTO deliveries_new (
            sequence, delivery_id, message_id, agent_id, session_id, branch_id, state,
            instance_id, error, reply_message_id, submitted_at, started_at, finished_at
        )
        SELECT d.sequence, d.delivery_id, d.message_id, d.agent_id, d.session_id, b.branch_id,
               d.state, d.instance_id, d.error, d.reply_message_id,
               d.submitted_at, d.started_at, d.finished_at
        FROM deliveries d LEFT JOIN action_chain_branches b
            ON b.session_id = d.session_id AND b.name = 'main'
    """)
    db.execute("DROP TABLE deliveries")
    db.execute("DROP TABLE messages")
    db.execute("ALTER TABLE messages_new RENAME TO messages")
    db.execute("ALTER TABLE deliveries_new RENAME TO deliveries")
    for index in (*_INDEXES, _BRANCH_INDEX):
        db.execute(index)
