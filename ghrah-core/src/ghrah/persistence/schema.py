"""三域数据的结构、版本检查和固定聊天数据迁移。"""

import sqlite3

from ghrah.agents.directory import AgentSession
from ghrah.agents.retirement import SCHEMA as AGENT_RETIREMENT_SCHEMA
from ghrah.communication.managed_messages import MANAGED_MESSAGE_SCHEMA
from ghrah.communication.room_history import ROOM_HISTORY_SCHEMA
from ghrah.persistence.action_chain_archive_receipts import ARCHIVE_MODEL_RECEIPTS_SCHEMA
from ghrah.persistence.action_chain_archives import ActionArchives
from ghrah.persistence.action_chain_cold_schema import (
    ARCHIVE_DIRECTORY_SCHEMA,
    ARCHIVE_INDEX_SCHEMA,
    COLD_ACTION_CHAIN_SCHEMA,
    COLD_BRANCH_COMPACTION_SCHEMA,
    COLD_BRANCH_CONFIGURATION_SCHEMA,
    upgrade_archive_indexes,
    upgrade_cold_action_chain,
)
from ghrah.persistence.action_chain_schema import (
    ACTION_CHAIN_SCHEMA,
    ACTION_CHAIN_TRIGGERS,
    ensure_main_root,
    upgrade_action_chain,
    upgrade_controlled_action_chain,
)
from ghrah.persistence.action_chain_storage_schema import upgrade_action_chain_storage
from ghrah.persistence.branch_compaction_schema import (
    BRANCH_COMPACTION_SCHEMA,
    BRANCH_OBSERVATION_SCHEMA,
)
from ghrah.persistence.branch_configuration_schema import (
    BRANCH_CONFIGURATION_SCHEMA,
    SEED_NEW_SESSION,
    TURN_TOOL_SNAPSHOTS,
    migrate_branch_configurations,
    replace_session_seed_trigger,
)
from ghrah.persistence.branch_fork_schema import BRANCH_FORK_SCHEMA, upgrade_branch_fork
from ghrah.persistence.branch_management_schema import (
    BRANCH_BASE_SCHEMA,
    BRANCH_MANAGEMENT_SCHEMA,
    upgrade_branch_management,
)
from ghrah.persistence.context_schema import CONTEXT_SCHEMA
from ghrah.persistence.database import APPLICATION_ID, transaction
from ghrah.persistence.human_input_schema import HUMAN_INPUT_SCHEMA, RESTORE_PENDING_INPUT_WAIT
from ghrah.persistence.legacy_summary_migration import anchor_session_summaries
from ghrah.persistence.message_schema import (
    MESSAGE_SCHEMA,
    ROOM_MESSAGE_INDEX,
    ROOM_ROUTE_UPGRADE,
    migrate_branch_delivery,
    migrate_message_deliveries,
    upgrade_controlled_deliveries,
)
from ghrah.persistence.turn_control_schema import TURN_CONTROL_SCHEMA

SCHEMA_VERSION = 30
_MODEL_OPTIONS = "model_options TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(model_options))"
_AGENT_DEFAULT_BINDING = "agent_default INTEGER NOT NULL DEFAULT 1 CHECK (agent_default IN (0, 1))"
AGENT_EXECUTION_POLICIES = """
CREATE TABLE agent_execution_policies (
    agent_id TEXT PRIMARY KEY REFERENCES agents(agent_id),
    configured_slots INTEGER CHECK (configured_slots BETWEEN 1 AND 4),
    revision INTEGER NOT NULL CHECK (revision > 0)
)
"""
DEFAULT_AGENT_ID = "default"
DEFAULT_SESSION_ID = "default"
_DEFAULT_BRANCH_ID = "default"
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

MANAGED_TOOL_SCHEMA = """
CREATE TABLE managed_tool_calls (
    turn_id TEXT NOT NULL REFERENCES turns(turn_id),
    model_step INTEGER NOT NULL CHECK (model_step > 0),
    position INTEGER NOT NULL CHECK (position >= 0),
    call_id TEXT NOT NULL,
    tool_name TEXT NOT NULL,
    arguments TEXT NOT NULL,
    visible_text TEXT NOT NULL,
    binding_id TEXT,
    tool_ref TEXT,
    target_ref TEXT CHECK (target_ref IS NULL OR json_valid(target_ref)),
    model_generation INTEGER NOT NULL CHECK (model_generation > 0),
    model_instance_id TEXT NOT NULL,
    configuration_node_id TEXT NOT NULL,
    endpoint_revision TEXT,
    execution_generation INTEGER,
    state TEXT NOT NULL DEFAULT 'pending' CHECK (state IN ('pending', 'running', 'returned')),
    result TEXT,
    error_code TEXT,
    PRIMARY KEY (turn_id, model_step, position),
    UNIQUE (turn_id, call_id),
    CHECK ((binding_id IS NULL) = (tool_ref IS NULL)),
    CHECK ((state = 'pending') = (execution_generation IS NULL)),
    CHECK ((state = 'returned') = (result IS NOT NULL))
)
"""

MODEL_USAGE_SCHEMA = (
    """
    CREATE TABLE model_usage (
        call_id TEXT PRIMARY KEY,
        agent_id TEXT NOT NULL,
        session_id TEXT NOT NULL,
        turn_id TEXT NOT NULL REFERENCES turns(turn_id),
        room_id TEXT,
        endpoint TEXT,
        model TEXT,
        purpose TEXT NOT NULL,
        recorded_at INTEGER NOT NULL,
        input_tokens INTEGER,
        output_tokens INTEGER,
        cache_read_tokens INTEGER,
        cache_write_tokens INTEGER,
        FOREIGN KEY (agent_id, session_id) REFERENCES sessions(agent_id, session_id)
    )
    """,
    "CREATE INDEX model_usage_by_agent ON model_usage (agent_id, recorded_at)",
    "CREATE INDEX model_usage_by_room ON model_usage (agent_id, room_id, recorded_at)",
)


DELIVERY_GENERATION = """
ALTER TABLE deliveries ADD COLUMN execution_generation INTEGER NOT NULL DEFAULT 0
CHECK (execution_generation >= 0)
"""
USAGE_GENERATION = """
ALTER TABLE model_usage ADD COLUMN execution_generation INTEGER NOT NULL DEFAULT 0
CHECK (execution_generation >= 0)
"""

SCHEMA = (
    f"""
    CREATE TABLE agents (
        agent_id TEXT PRIMARY KEY,
        name TEXT NOT NULL UNIQUE,
        template_id TEXT NOT NULL,
        model_endpoint TEXT,
        system_prompt TEXT NOT NULL,
        config_revision INTEGER NOT NULL DEFAULT 0,
        {_MODEL_OPTIONS}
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
    *MESSAGE_SCHEMA,
    ROOM_HISTORY_SCHEMA,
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
    f"""
    CREATE TABLE tool_bindings (
        binding_id TEXT PRIMARY KEY,
        agent_id TEXT NOT NULL REFERENCES agents(agent_id),
        name TEXT NOT NULL,
        package TEXT NOT NULL,
        version TEXT NOT NULL,
        member TEXT NOT NULL,
        {_AGENT_DEFAULT_BINDING},
        UNIQUE (agent_id, name),
        FOREIGN KEY (package, version, member) REFERENCES ability_members(package, version, member)
    )
    """,
    PROJECT_AGENT_SOURCES,
    *MODEL_USAGE_SCHEMA,
    USAGE_GENERATION,
    *COLD_ACTION_CHAIN_SCHEMA,
    *ARCHIVE_DIRECTORY_SCHEMA,
    ARCHIVE_INDEX_SCHEMA,
    BRANCH_MANAGEMENT_SCHEMA[-1],
    BRANCH_BASE_SCHEMA,
    *BRANCH_FORK_SCHEMA,
    *ARCHIVE_MODEL_RECEIPTS_SCHEMA,
    *TURN_CONTROL_SCHEMA,
    AGENT_EXECUTION_POLICIES,
    *CONTEXT_SCHEMA,
    *COLD_BRANCH_COMPACTION_SCHEMA,
    *BRANCH_OBSERVATION_SCHEMA,
    *COLD_BRANCH_CONFIGURATION_SCHEMA,
    TURN_TOOL_SNAPSHOTS,
    SEED_NEW_SESSION,
    MANAGED_TOOL_SCHEMA,
    MANAGED_MESSAGE_SCHEMA,
    *HUMAN_INPUT_SCHEMA,
    AGENT_RETIREMENT_SCHEMA,
)


def _has_table(db: sqlite3.Connection, name: str) -> bool:
    return (
        db.execute(
            "SELECT 1 FROM sqlite_schema WHERE name = ? AND type = 'table'", (name,)
        ).fetchone()
        is not None
    )


def initialize_database(db: sqlite3.Connection) -> None:
    """打开当前 Core 数据，或原子升级本分支的旧库。"""
    owner = db.execute("PRAGMA application_id").fetchone()[0]
    version = db.execute("PRAGMA user_version").fetchone()[0]
    if (owner, version) == (APPLICATION_ID, SCHEMA_VERSION):
        required = (
            "human_input_requests",
            "retired_agents",
            "action_chain_turn_origins",
            "action_archive_blocks",
            "action_archive_turn_ends",
            "action_archive_indexes",
            "action_archive_model_receipts",
            "action_model_replies",
            "action_fork_history",
            "action_chain_branch_bases",
        )
        if not all(_has_table(db, table) for table in required):
            raise ValueError("Core 数据库来自未合并的迁移分支")
        trigger = db.execute(
            "SELECT sql FROM sqlite_schema WHERE type = 'trigger' AND name = ?",
            ("seed_session_configuration",),
        ).fetchone()
        # SQL 修正适用于新旧 SQLite，保留数据格式版本以支持回退。
        if trigger is None or trigger[0] != SEED_NEW_SESSION.strip():
            with transaction(db):
                replace_session_seed_trigger(db)
        return
    if owner == APPLICATION_ID and 2 <= version < SCHEMA_VERSION:
        _upgrade_database(db, version)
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


def _upgrade_database(db: sqlite3.Connection, version: int) -> None:
    # SQLite 更换带 UNIQUE 约束且被其他表引用的表时需要暂离外键执行，
    # 整个升级在独占连接的一个事务内完成，提交前统一检查外键。
    db.execute("PRAGMA foreign_keys = OFF")
    try:
        with transaction(db):
            db.execute(AGENT_RETIREMENT_SCHEMA)
            if not any(
                row[1] == "model_options" for row in db.execute("PRAGMA table_info(agents)")
            ):
                db.execute(f"ALTER TABLE agents ADD COLUMN {_MODEL_OPTIONS}")
            if version == 2:
                db.execute("ALTER TABLE ability_packages ADD COLUMN definition_digest TEXT")
            if version <= 3:
                db.execute(PROJECT_AGENT_SOURCES)
            if version < 5:
                migrate_message_deliveries(db)
            elif version < 7:
                if version == 5:
                    for field in ("submitted_at", "started_at", "finished_at"):
                        db.execute(f"ALTER TABLE deliveries ADD COLUMN {field} TEXT")
                    db.execute(ROOM_MESSAGE_INDEX)
                db.execute("ALTER TABLE messages ADD COLUMN blocks TEXT NOT NULL DEFAULT '[]'")
            if version < 8:
                for statement in MODEL_USAGE_SCHEMA:
                    db.execute(statement)
            if version < 11:
                if version >= 9:
                    db.execute("DROP TRIGGER action_chain_check_turn")
                    db.execute("DROP TRIGGER action_chain_settle_turn")
                else:
                    for statement in ACTION_CHAIN_SCHEMA:
                        db.execute(statement)
                if version < 10:
                    for statement in CONTEXT_SCHEMA:
                        db.execute(statement)
                migrate_branch_delivery(db)
                for statement in ACTION_CHAIN_TRIGGERS:
                    db.execute(statement)
            if version < 12:
                db.execute(ROOM_ROUTE_UPGRADE)
            if version < 13:
                db.execute(DELIVERY_GENERATION)
                db.execute(
                    "UPDATE deliveries SET execution_generation = 1 WHERE instance_id IS NOT NULL"
                )
                db.execute(USAGE_GENERATION)
                upgrade_action_chain(db)
                for statement in BRANCH_CONFIGURATION_SCHEMA:
                    db.execute(statement)
                migrate_branch_configurations(db)
                db.execute(SEED_NEW_SESSION)
            else:
                replace_session_seed_trigger(db)
            if version < 16:
                _backfill_room_roots(db)
                _backfill_usage_generations(db)
            if version < 15:
                db.execute("DROP TRIGGER action_chain_settle_turn")
                db.execute("DROP TRIGGER action_chain_check_turn")
                upgrade_controlled_deliveries(db)
                for statement in TURN_CONTROL_SCHEMA:
                    db.execute(statement)
            _upgrade_branch_execution(db)
            if not any(
                row[1] == "target_ref"
                for row in db.execute("PRAGMA table_info(managed_tool_calls)")
            ):
                db.execute(
                    "ALTER TABLE managed_tool_calls ADD COLUMN target_ref TEXT "
                    "CHECK (target_ref IS NULL OR json_valid(target_ref))"
                )
            db.execute(TURN_TOOL_SNAPSHOTS)
            if not any(
                row[1] == "agent_default" for row in db.execute("PRAGMA table_info(tool_bindings)")
            ):
                db.execute(f"ALTER TABLE tool_bindings ADD COLUMN {_AGENT_DEFAULT_BINDING}")
            if version < 20:
                db.execute(ROOM_HISTORY_SCHEMA)
            # 工具分支的候选 v18 已保存人类输入，且曾可升级到没有答复入口的 v20。
            if not _has_table(db, "human_input_requests"):
                for statement in HUMAN_INPUT_SCHEMA:
                    db.execute(statement)
            else:
                db.execute(RESTORE_PENDING_INPUT_WAIT)
            if version < 24 or not _has_table(db, "action_chain_turn_origins"):
                upgrade_action_chain_storage(db)
            if version < 25 or not _has_table(db, "action_archive_blocks"):
                upgrade_cold_action_chain(db)
            if not _has_table(db, "action_archive_indexes"):
                upgrade_archive_indexes(db)
            upgrade_branch_management(db)
            upgrade_branch_fork(db)
            if not _has_table(db, "action_archive_model_receipts"):
                for statement in ARCHIVE_MODEL_RECEIPTS_SCHEMA:
                    db.execute(statement)
                ActionArchives(db).backfill_model_receipts()
            if db.execute("PRAGMA foreign_key_check").fetchone() is not None:
                raise sqlite3.IntegrityError("分支投递迁移后存在无效引用")
            db.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
    finally:
        db.execute("PRAGMA foreign_keys = ON")


def _upgrade_branch_execution(db: sqlite3.Connection) -> None:
    # 两条候选分支用过相同版本号，按已有表判断缺少哪一侧的迁移。
    tables = {row[0] for row in db.execute("SELECT name FROM sqlite_schema WHERE type = 'table'")}
    if "agent_execution_policies" not in tables:
        db.execute(AGENT_EXECUTION_POLICIES)
    if "managed_tool_calls" not in tables:
        db.execute(MANAGED_TOOL_SCHEMA)
    if "managed_message_effects" not in tables:
        db.execute(MANAGED_MESSAGE_SCHEMA)
    if "branch_summary_versions" not in tables:
        db.execute("DROP TRIGGER IF EXISTS action_chain_settle_turn")
        db.execute("DROP TRIGGER IF EXISTS action_chain_check_turn")
        upgrade_controlled_action_chain(db, summarized=True)
        for statement in BRANCH_COMPACTION_SCHEMA:
            db.execute(statement)
        anchor_session_summaries(db)
    if "branch_context_observations" not in tables:
        for statement in BRANCH_OBSERVATION_SCHEMA:
            db.execute(statement)


def _backfill_room_roots(db: sqlite3.Connection) -> None:
    rows = db.execute("""
        SELECT s.agent_id, s.session_id, s.name, p.project_id
        FROM sessions s JOIN project_agent_sources p USING (agent_id)
        LEFT JOIN action_chain_branches b ON b.session_id = s.session_id AND b.name = 'main'
        WHERE s.name GLOB 'room/*' AND b.head_node_id IS NULL
    """).fetchall()
    for agent_id, session_id, name, project_id in rows:
        room = AgentSession(agent_id, session_id, name).room_scope
        if room is not None and room[0] == project_id:
            ensure_main_root(db, session_id)


def _backfill_usage_generations(db: sqlite3.Connection) -> None:
    # v13 的新对话计量已保存领取代次，零值来自更早的单次领取实现。
    db.execute("""
        UPDATE model_usage AS usage
        SET execution_generation = delivery.execution_generation
        FROM turns JOIN deliveries AS delivery USING (delivery_id)
        WHERE usage.turn_id = turns.turn_id AND usage.purpose = 'dialogue'
          AND usage.execution_generation = 0 AND delivery.execution_generation > 0
    """)


def _import_fixed_chat(db: sqlite3.Connection) -> None:
    db.execute(
        "INSERT INTO agents (agent_id, name, template_id, system_prompt) VALUES (?, ?, ?, '')",
        (DEFAULT_AGENT_ID, "默认 Agent", "fixed-chat"),
    )
    db.execute(
        "INSERT INTO sessions (agent_id, session_id, name) VALUES (?, ?, ?)",
        (DEFAULT_AGENT_ID, DEFAULT_SESSION_ID, "default"),
    )
    db.execute(
        "INSERT INTO action_chain_branches (session_id, branch_id, name) VALUES (?, ?, 'main')",
        (DEFAULT_SESSION_ID, _DEFAULT_BRANCH_ID),
    )
    db.execute("""
        INSERT INTO messages (message_id, sender_id, sender_is_agent, client_request_id, text, kind)
        SELECT message_id, 'room', 0, client_request_id, text, 'request' FROM fixed_chat_turns
    """)
    db.execute(
        """
        INSERT INTO messages (message_id, sender_id, sender_is_agent, sender_session_id,
                              sender_branch_id, text, kind, reply_to)
        SELECT reply_id, ?, 1, ?, ?, reply, 'response', message_id
        FROM fixed_chat_turns WHERE state = 'completed'
    """,
        (DEFAULT_AGENT_ID, DEFAULT_SESSION_ID, _DEFAULT_BRANCH_ID),
    )
    db.execute(
        """
        INSERT INTO deliveries (sequence, delivery_id, message_id, agent_id, session_id, branch_id,
                                state, error, reply_message_id)
        SELECT sequence, lower(hex(randomblob(16))), message_id, ?, ?, ?,
               CASE state WHEN 'queued' THEN 'pending' WHEN 'running' THEN 'interrupted'
                    ELSE state END,
               CASE state WHEN 'running' THEN 'TURN_INTERRUPTED' ELSE error END, reply_id
        FROM fixed_chat_turns
    """,
        (DEFAULT_AGENT_ID, DEFAULT_SESSION_ID, _DEFAULT_BRANCH_ID),
    )
    db.execute("""
        INSERT INTO turns (turn_id, delivery_id)
        SELECT legacy.turn_id, d.delivery_id FROM fixed_chat_turns legacy
        JOIN deliveries d ON d.message_id = legacy.message_id
    """)
    db.execute("""
        UPDATE messages SET sender_turn_id = (
            SELECT t.turn_id FROM turns t JOIN deliveries d USING (delivery_id)
            WHERE d.reply_message_id = messages.message_id
        ) WHERE kind = 'response'
    """)
    db.execute("DROP TABLE fixed_chat_turns")
