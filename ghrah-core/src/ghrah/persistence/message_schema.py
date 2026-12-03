"""消息、投递和轮次的 SQLite 结构与一对多关系迁移。"""

import sqlite3

_MESSAGES = """
CREATE TABLE {messages} (
    message_id TEXT PRIMARY KEY,
    sender_id TEXT NOT NULL,
    sender_is_agent INTEGER NOT NULL CHECK (sender_is_agent IN (0, 1)),
    sender_session_id TEXT,
    client_request_id TEXT,
    text TEXT NOT NULL,
    blocks TEXT NOT NULL DEFAULT '[]',
    kind TEXT NOT NULL CHECK (kind IN ('request', 'notification', 'response')),
    reply_to TEXT REFERENCES {messages}(message_id),
    project_id TEXT,
    room_id TEXT,
    FOREIGN KEY (sender_id, sender_session_id) REFERENCES sessions(agent_id, session_id),
    CHECK ((kind = 'response') = (reply_to IS NOT NULL)),
    CHECK (sender_is_agent = (sender_session_id IS NOT NULL)),
    CHECK ((project_id IS NULL) = (room_id IS NULL)),
    UNIQUE (sender_is_agent, sender_id, client_request_id),
    UNIQUE (message_id, reply_to, sender_id, sender_session_id)
)
"""
_DELIVERIES = """
CREATE TABLE {deliveries} (
    sequence INTEGER PRIMARY KEY,
    delivery_id TEXT NOT NULL UNIQUE,
    message_id TEXT NOT NULL REFERENCES {messages}(message_id),
    agent_id TEXT NOT NULL,
    session_id TEXT NOT NULL,
    state TEXT NOT NULL CHECK (
        state IN ('pending', 'processing', 'completed', 'failed', 'interrupted')
    ),
    instance_id TEXT,
    error TEXT,
    reply_message_id TEXT UNIQUE,
    submitted_at TEXT,
    started_at TEXT,
    finished_at TEXT,
    UNIQUE (message_id, agent_id, session_id),
    FOREIGN KEY (agent_id, session_id) REFERENCES sessions(agent_id, session_id),
    FOREIGN KEY (agent_id, instance_id) REFERENCES agent_runs(agent_id, instance_id),
    FOREIGN KEY (reply_message_id, message_id, agent_id, session_id)
        REFERENCES {messages}(message_id, reply_to, sender_id, sender_session_id),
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
MESSAGE_SCHEMA = (
    _MESSAGES.format(messages="messages"),
    _DELIVERIES.format(messages="messages", deliveries="deliveries"),
    _TURNS.format(deliveries="deliveries", turns="turns"),
    *_INDEXES,
)


def migrate_message_deliveries(db: sqlite3.Connection) -> None:
    """在调用方事务内逐行保留旧标识，并将旧回复回填到投递。"""
    db.execute(_MESSAGES.format(messages="messages_new"))
    db.execute(_DELIVERIES.format(messages="messages_new", deliveries="deliveries_new"))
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
