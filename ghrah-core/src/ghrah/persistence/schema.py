"""三域数据的结构、版本检查和固定聊天数据迁移。"""

import sqlite3

from ghrah.persistence.database import APPLICATION_ID, transaction

SCHEMA_VERSION = 4
DEFAULT_AGENT_ID = "default"
DEFAULT_SESSION_ID = "default"
PROJECT_AGENT_SOURCES = """
CREATE TABLE project_agent_sources (
    agent_id TEXT PRIMARY KEY REFERENCES agents(agent_id),
    project_id TEXT NOT NULL,
    request_id TEXT NOT NULL UNIQUE,
    fingerprint TEXT NOT NULL,
    template_revision INTEGER NOT NULL CHECK (template_revision > 0),
    max_iterations INTEGER NOT NULL,
    communication_timeout REAL NOT NULL
)
"""

SCHEMA = (
    """
    CREATE TABLE agents (
        agent_id TEXT PRIMARY KEY,
        name TEXT NOT NULL UNIQUE,
        template_id TEXT NOT NULL,
        model_endpoint TEXT,
        system_prompt TEXT NOT NULL,
        config_revision INTEGER NOT NULL DEFAULT 0
    )
    """,
    """
    CREATE TABLE sessions (
        agent_id TEXT NOT NULL REFERENCES agents(agent_id),
        session_id TEXT NOT NULL UNIQUE,
        name TEXT NOT NULL,
        PRIMARY KEY (agent_id, session_id),
        UNIQUE (agent_id, name)
    )
    """,
    """
    CREATE TABLE agent_runs (
        instance_id TEXT PRIMARY KEY,
        agent_id TEXT NOT NULL REFERENCES agents(agent_id),
        active INTEGER NOT NULL CHECK (active IN (0, 1)),
        UNIQUE (agent_id, instance_id)
    )
    """,
    "CREATE UNIQUE INDEX active_agent_run ON agent_runs (agent_id) WHERE active = 1",
    """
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
    """,
    """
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
    """,
    "CREATE INDEX agent_delivery_queue ON deliveries (agent_id, state, sequence)",
    "CREATE INDEX session_delivery_order ON deliveries (agent_id, session_id, sequence)",
    "CREATE UNIQUE INDEX processing_delivery ON deliveries (agent_id) WHERE state = 'processing'",
    """
    CREATE TABLE turns (
        turn_id TEXT PRIMARY KEY,
        delivery_id TEXT NOT NULL UNIQUE REFERENCES deliveries(delivery_id)
    )
    """,
    """
    CREATE TABLE ability_packages (
        package TEXT NOT NULL,
        version TEXT NOT NULL,
        definition_digest TEXT,
        PRIMARY KEY (package, version)
    )
    """,
    """
    CREATE TABLE ability_members (
        package TEXT NOT NULL,
        version TEXT NOT NULL,
        member TEXT NOT NULL,
        description TEXT NOT NULL,
        parameters TEXT NOT NULL,
        PRIMARY KEY (package, version, member),
        FOREIGN KEY (package, version) REFERENCES ability_packages(package, version)
    )
    """,
    """
    CREATE TABLE ability_grants (
        agent_id TEXT NOT NULL REFERENCES agents(agent_id),
        package TEXT NOT NULL,
        version TEXT NOT NULL,
        member TEXT NOT NULL,
        source TEXT NOT NULL CHECK (source IN ('admin', 'template')),
        allowed INTEGER NOT NULL CHECK (allowed IN (0, 1)),
        PRIMARY KEY (agent_id, package, version, member, source),
        FOREIGN KEY (package, version, member) REFERENCES ability_members(package, version, member)
    )
    """,
    """
    CREATE VIEW allowed_tool_grants AS
    SELECT agent_id, package, version, member
    FROM ability_grants
    GROUP BY agent_id, package, version, member
    HAVING COALESCE(
        MAX(CASE WHEN source = 'admin' THEN allowed END),
        MAX(CASE WHEN source = 'template' THEN allowed END)
    ) = 1
    """,
    """
    CREATE TABLE tool_bindings (
        binding_id TEXT PRIMARY KEY,
        agent_id TEXT NOT NULL REFERENCES agents(agent_id),
        name TEXT NOT NULL,
        package TEXT NOT NULL,
        version TEXT NOT NULL,
        member TEXT NOT NULL,
        UNIQUE (agent_id, name),
        FOREIGN KEY (package, version, member) REFERENCES ability_members(package, version, member)
    )
    """,
    PROJECT_AGENT_SOURCES,
)


def initialize_database(db: sqlite3.Connection) -> None:
    """打开当前 Core 数据，或原子升级本分支的固定聊天库。"""
    owner = db.execute("PRAGMA application_id").fetchone()[0]
    version = db.execute("PRAGMA user_version").fetchone()[0]
    if (owner, version) == (APPLICATION_ID, SCHEMA_VERSION):
        return
    if owner == APPLICATION_ID and version in (2, 3):
        with transaction(db):
            if version == 2:
                db.execute("ALTER TABLE ability_packages ADD COLUMN definition_digest TEXT")
            db.execute(PROJECT_AGENT_SOURCES)
            db.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
        return
    empty = (owner, version) == (0, 0) and db.execute(
        "SELECT 1 FROM sqlite_schema LIMIT 1"
    ).fetchone() is None
    if not empty and (owner, version) != (APPLICATION_ID, 1):
        raise ValueError("Core 数据库版本不兼容")
    with transaction(db):
        if not empty:
            db.execute("ALTER TABLE turns RENAME TO fixed_chat_turns")
        for statement in SCHEMA:
            db.execute(statement)
        if not empty:
            _import_fixed_chat(db)
        db.execute(f"PRAGMA application_id = {APPLICATION_ID}")
        db.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")


def _import_fixed_chat(db: sqlite3.Connection) -> None:
    db.execute(
        "INSERT INTO agents (agent_id, name, template_id, system_prompt) VALUES (?, ?, ?, '')",
        (DEFAULT_AGENT_ID, "默认 Agent", "fixed-chat"),
    )
    db.execute(
        "INSERT INTO sessions (agent_id, session_id, name) VALUES (?, ?, ?)",
        (DEFAULT_AGENT_ID, DEFAULT_SESSION_ID, "default"),
    )
    db.execute("""
        INSERT INTO messages (message_id, sender_id, sender_is_agent, client_request_id, text, kind)
        SELECT message_id, 'room', 0, client_request_id, text, 'request' FROM fixed_chat_turns
    """)
    db.execute(
        """
        INSERT INTO messages (message_id, sender_id, sender_is_agent, sender_session_id,
                              text, kind, reply_to)
        SELECT reply_id, ?, 1, ?, reply, 'response', message_id
        FROM fixed_chat_turns WHERE state = 'completed'
    """,
        (DEFAULT_AGENT_ID, DEFAULT_SESSION_ID),
    )
    db.execute(
        """
        INSERT INTO deliveries (sequence, delivery_id, message_id, agent_id, session_id, state,
                                error)
        SELECT sequence, lower(hex(randomblob(16))), message_id, ?, ?,
               CASE state WHEN 'queued' THEN 'pending' WHEN 'running' THEN 'interrupted'
                    ELSE state END,
               CASE state WHEN 'running' THEN 'TURN_INTERRUPTED' ELSE error END
        FROM fixed_chat_turns
    """,
        (DEFAULT_AGENT_ID, DEFAULT_SESSION_ID),
    )
    db.execute("""
        INSERT INTO turns (turn_id, delivery_id)
        SELECT legacy.turn_id, d.delivery_id FROM fixed_chat_turns legacy
        JOIN deliveries d ON d.message_id = legacy.message_id
    """)
    db.execute("DROP TABLE fixed_chat_turns")
