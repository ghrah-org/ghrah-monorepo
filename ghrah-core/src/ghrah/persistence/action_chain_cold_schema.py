"""冷热节点共享的分支引用及 SQL 发布目录。"""

import sqlite3

from .action_chain_schema import action_node_table
from .action_chain_storage_schema import HOT_ACTION_CHAIN_SCHEMA
from .branch_compaction_schema import BRANCH_COMPACTION_SCHEMA
from .branch_configuration_schema import BRANCH_CONFIGURATION_SCHEMA
from .branch_management_schema import BRANCH_ARCHIVED, BRANCH_DISPLAY, upgrade_branch_management

_COLD_NODES = dict(
    configurable=True, controlled=True, summarized=True, durable_sequence=True, archive_parents=True
)
_BRANCH_HEAD = (
    "FOREIGN KEY (session_id, head_node_id) REFERENCES action_chain_nodes(session_id, node_id)"
)
_SNAPSHOT_HEAD = " REFERENCES action_chain_nodes(node_id)"
_COMPACTION_HEAD = (
    "FOREIGN KEY (session_id, expected_head) REFERENCES action_chain_nodes(session_id, node_id)"
)


def _without_line(statement: str, line: str) -> str:
    """沿原表定义移除需要跨存储层解析的外键。"""
    return "\n".join(part for part in statement.split("\n") if part.strip().rstrip(",") != line)


_BRANCHES = (
    _without_line(HOT_ACTION_CHAIN_SCHEMA[0], _BRANCH_HEAD)
    .replace("UNIQUE (session_id, branch_id),", "UNIQUE (session_id, branch_id)")
    .replace(
        "UNIQUE (session_id, name),",
        f"{BRANCH_DISPLAY}, {BRANCH_ARCHIVED}, UNIQUE (session_id, name),",
    )
)
_SNAPSHOTS = BRANCH_CONFIGURATION_SCHEMA[2].replace(
    "head_node_id TEXT NOT NULL" + _SNAPSHOT_HEAD, "head_node_id TEXT NOT NULL"
)
_COMPACTIONS = _without_line(BRANCH_COMPACTION_SCHEMA[0], _COMPACTION_HEAD)
_SUMMARIES = BRANCH_COMPACTION_SCHEMA[4].replace(
    "node_id TEXT PRIMARY KEY REFERENCES action_chain_nodes(node_id)", "node_id TEXT PRIMARY KEY"
)

COLD_BRANCH_CONFIGURATION_SCHEMA = (
    *BRANCH_CONFIGURATION_SCHEMA[:2],
    _SNAPSHOTS,
    BRANCH_CONFIGURATION_SCHEMA[3],
)
COLD_BRANCH_COMPACTION_SCHEMA = (
    _COMPACTIONS,
    *BRANCH_COMPACTION_SCHEMA[1:4],
    _SUMMARIES,
    BRANCH_COMPACTION_SCHEMA[5],
)
COLD_ACTION_CHAIN_SCHEMA = (
    _BRANCHES,
    action_node_table("action_chain_nodes", **_COLD_NODES),
    *HOT_ACTION_CHAIN_SCHEMA[2:],
)
ARCHIVE_DIRECTORY_SCHEMA = (
    """
    CREATE TABLE IF NOT EXISTS action_archive_batches (
        agent_id TEXT NOT NULL REFERENCES agents(agent_id),
        request_id TEXT NOT NULL,
        session_id TEXT NOT NULL,
        branch_id TEXT NOT NULL,
        keep_recent INTEGER NOT NULL CHECK (keep_recent >= 0),
        previous_end INTEGER NOT NULL CHECK (previous_end >= 0),
        published_end INTEGER NOT NULL CHECK (published_end > previous_end),
        index_id TEXT NOT NULL,
        PRIMARY KEY (agent_id, request_id),
        UNIQUE (agent_id, published_end),
        FOREIGN KEY (session_id, branch_id) REFERENCES action_chain_branches(session_id, branch_id)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS action_archive_blocks (
        agent_id TEXT NOT NULL,
        request_id TEXT NOT NULL,
        session_id TEXT NOT NULL,
        branch_id TEXT NOT NULL,
        first_sequence INTEGER NOT NULL CHECK (first_sequence > 0),
        last_sequence INTEGER NOT NULL CHECK (last_sequence >= first_sequence),
        node_count INTEGER NOT NULL CHECK (node_count BETWEEN 1 AND 512),
        parent_node_id TEXT,
        byte_offset INTEGER NOT NULL CHECK (byte_offset >= 0),
        byte_length INTEGER NOT NULL CHECK (byte_length > 0),
        digest TEXT NOT NULL,
        PRIMARY KEY (agent_id, branch_id, first_sequence),
        FOREIGN KEY (agent_id, request_id) REFERENCES action_archive_batches(agent_id, request_id),
        FOREIGN KEY (session_id, branch_id) REFERENCES action_chain_branches(session_id, branch_id)
    )
    """,
    "CREATE INDEX IF NOT EXISTS action_archive_session ON action_archive_blocks(session_id)",
    "CREATE INDEX IF NOT EXISTS action_archive_batch "
    "ON action_archive_blocks(agent_id, request_id, byte_offset)",
    """
    CREATE TABLE IF NOT EXISTS action_archive_turn_ends (
        turn_id TEXT PRIMARY KEY REFERENCES turns(turn_id),
        node_id TEXT NOT NULL UNIQUE
    )
    """,
)


ARCHIVE_INDEX_SCHEMA = """
CREATE TABLE IF NOT EXISTS action_archive_indexes (
    agent_id TEXT NOT NULL REFERENCES agents(agent_id),
    index_id TEXT NOT NULL,
    level INTEGER NOT NULL CHECK (level >= 0),
    entry_count INTEGER NOT NULL CHECK (entry_count BETWEEN 1 AND 65536),
    PRIMARY KEY (agent_id, index_id)
)
"""


def upgrade_archive_indexes(db: sqlite3.Connection) -> None:
    """把旧批次的索引纳入独立目录，保留原始发布回执。"""
    db.execute(ARCHIVE_INDEX_SCHEMA)
    db.execute("""
        INSERT OR IGNORE INTO action_archive_indexes
        SELECT batches.agent_id, batches.index_id, 0, SUM(blocks.node_count)
        FROM action_archive_batches batches JOIN action_archive_blocks blocks
        USING (agent_id, request_id)
        GROUP BY batches.agent_id, batches.index_id
    """)


def _replace(db: sqlite3.Connection, table: str, ddl: str, columns: str = "") -> None:
    temporary = f"{table}_new"
    db.execute(ddl.replace(f"CREATE TABLE {table} (", f"CREATE TABLE {temporary} (", 1))
    if columns:
        db.execute(f"INSERT INTO {temporary} ({columns}) SELECT {columns} FROM {table}")
    else:
        db.execute(f"INSERT INTO {temporary} SELECT * FROM {table}")
    db.execute(f"DROP TABLE {table}")
    db.execute(f"ALTER TABLE {temporary} RENAME TO {table}")


def upgrade_cold_action_chain(db: sqlite3.Connection) -> None:
    """保留全部热节点，解除 Head 和父边对物理热表的依赖。"""
    sequence = db.execute(
        "SELECT seq FROM sqlite_sequence WHERE name='action_chain_nodes'"
    ).fetchone()
    for trigger in ("action_chain_settle_turn", "follow_branch_configuration_head"):
        db.execute(f"DROP TRIGGER IF EXISTS {trigger}")
    upgrade_branch_management(db)
    # 更换两张相互引用的表时，现有触发器和引用保留正式名称。
    db.execute("PRAGMA legacy_alter_table = ON")
    try:
        _replace(db, "action_chain_nodes", COLD_ACTION_CHAIN_SCHEMA[1])
        _replace(
            db,
            "action_chain_branches",
            _BRANCHES,
            "branch_id, session_id, name, head_node_id, display_name, archived",
        )
        _replace(db, "branch_configuration_snapshots", _SNAPSHOTS)
        _replace(db, "branch_compaction_requests", _COMPACTIONS)
        _replace(db, "branch_summary_versions", _SUMMARIES)
    finally:
        db.execute("PRAGMA legacy_alter_table = OFF")
    if sequence is not None:
        current = db.execute(
            "SELECT seq FROM sqlite_sequence WHERE name='action_chain_nodes'"
        ).fetchone()
        if current is None:
            db.execute("INSERT INTO sqlite_sequence VALUES ('action_chain_nodes', ?)", sequence)
        elif current[0] < sequence[0]:
            db.execute("UPDATE sqlite_sequence SET seq=? WHERE name='action_chain_nodes'", sequence)
    # v24 的轮次起点是业务事实，保留现有表，只重建节点索引与触发器。
    for statement in (
        *COLD_ACTION_CHAIN_SCHEMA[2:7],
        *COLD_ACTION_CHAIN_SCHEMA[8:],
        BRANCH_CONFIGURATION_SCHEMA[3],
        *BRANCH_COMPACTION_SCHEMA[1:4],
        BRANCH_COMPACTION_SCHEMA[5],
        *ARCHIVE_DIRECTORY_SCHEMA,
    ):
        db.execute(statement)
