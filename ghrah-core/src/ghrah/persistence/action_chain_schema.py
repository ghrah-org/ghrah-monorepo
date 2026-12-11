"""Core 的会话分支、节点及投递终态的原子记录。"""

import sqlite3
from uuid import uuid4

ACTION_CHAIN_CHECK_TURN = """
    CREATE TRIGGER action_chain_check_turn BEFORE INSERT ON action_chain_nodes
    WHEN NEW.turn_id IS NOT NULL AND NOT EXISTS (
        SELECT 1 FROM turns t JOIN deliveries d USING (delivery_id)
        WHERE t.turn_id = NEW.turn_id AND d.session_id = NEW.session_id
            AND d.branch_id = NEW.branch_id AND d.instance_id = NEW.instance_id
    )
    BEGIN
        SELECT RAISE(ABORT, 'action chain node must belong to its turn branch and instance');
    END
    """

ACTION_CHAIN_SETTLE_TURN = """
    CREATE TRIGGER action_chain_settle_turn AFTER UPDATE OF state ON deliveries
    WHEN OLD.state = 'processing' AND NEW.state IN ('completed', 'failed', 'interrupted')
    BEGIN
        INSERT INTO action_chain_nodes (
            node_id, session_id, branch_id, parent_node_id, turn_id, instance_id, kind, error_code
        )
        SELECT 'end-' || NEW.delivery_id, n.session_id, n.branch_id, b.head_node_id,
               t.turn_id, OLD.instance_id, 'turn_' || NEW.state, NEW.error
        FROM turns t JOIN action_chain_nodes n ON n.turn_id = t.turn_id AND n.kind = 'turn_started'
        JOIN action_chain_branches b ON b.branch_id = n.branch_id
        WHERE t.delivery_id = NEW.delivery_id;
    END
    """

_NODE_TABLE = """
    CREATE TABLE {table} (
        sequence INTEGER PRIMARY KEY{sequence_allocator},
        node_id TEXT NOT NULL UNIQUE,
        session_id TEXT NOT NULL,
        branch_id TEXT NOT NULL,
        parent_node_id TEXT,
        turn_id TEXT REFERENCES turns(turn_id),
        instance_id TEXT REFERENCES agent_runs(instance_id),
        kind TEXT NOT NULL CHECK (kind IN (
            'root', 'turn_started', 'model_requested', 'model_replied',
            'tool_requested', 'tool_returned', 'turn_completed', 'turn_failed',
            'turn_interrupted'{metadata_kinds}{control_kind}
        )),
        recorded_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
        call_id TEXT,
        tool_name TEXT,
        error_code TEXT,
{generation}
        UNIQUE (session_id, node_id),
        FOREIGN KEY (session_id, branch_id) REFERENCES action_chain_branches(session_id, branch_id),
{parent_constraint}
        CHECK ((kind = 'root') = (parent_node_id IS NULL)),
        CHECK ((kind IN ('root'{metadata_kinds})) = (turn_id IS NULL)),
        CHECK ((kind IN ('root'{metadata_kinds})) = (instance_id IS NULL))
    )
"""


def action_node_table(
    table: str,
    *,
    configurable: bool = False,
    controlled: bool = False,
    summarized: bool = False,
    durable_sequence: bool = False,
    archive_parents: bool = False,
) -> str:
    """生成原执行链或支持配置节点的执行链表结构。"""
    return _NODE_TABLE.format(
        table=table,
        parent_constraint=""
        if archive_parents
        else (
            "        FOREIGN KEY (session_id, parent_node_id) "
            "REFERENCES action_chain_nodes(session_id, node_id),"
        ),
        sequence_allocator=" AUTOINCREMENT" if durable_sequence else "",
        generation=(
            "        execution_generation INTEGER NOT NULL DEFAULT 0 "
            "CHECK (execution_generation >= 0),"
            if configurable
            else ""
        ),
        metadata_kinds=(", 'configuration_changed'" if configurable else "")
        + (", 'summary_adopted'" if summarized else ""),
        control_kind=", 'turn_resumed'" if controlled else "",
    )


ACTION_CHAIN_SCHEMA = (
    """
    CREATE TABLE action_chain_branches (
        branch_id TEXT PRIMARY KEY,
        session_id TEXT NOT NULL REFERENCES sessions(session_id),
        name TEXT NOT NULL,
        head_node_id TEXT,
        UNIQUE (session_id, name),
        UNIQUE (session_id, branch_id),
        FOREIGN KEY (session_id, head_node_id) REFERENCES action_chain_nodes(session_id, node_id)
    )
    """,
    action_node_table("action_chain_nodes"),
    "CREATE UNIQUE INDEX action_chain_root ON action_chain_nodes(session_id) WHERE kind = 'root'",
    """
    CREATE UNIQUE INDEX action_chain_turn_start ON action_chain_nodes(turn_id)
    WHERE kind = 'turn_started'
    """,
    "CREATE INDEX action_chain_branch_history ON action_chain_nodes(branch_id, sequence)",
    """
    CREATE TRIGGER action_chain_check_parent BEFORE INSERT ON action_chain_nodes
    WHEN NEW.parent_node_id IS NOT (
        SELECT head_node_id FROM action_chain_branches WHERE branch_id = NEW.branch_id
    )
    BEGIN
        SELECT RAISE(ABORT, 'action chain parent must be the current branch head');
    END
    """,
    """
    CREATE TRIGGER action_chain_advance_head AFTER INSERT ON action_chain_nodes
    BEGIN
        UPDATE action_chain_branches SET head_node_id = NEW.node_id WHERE branch_id = NEW.branch_id;
    END
    """,
)

ACTION_CHAIN_TRIGGERS = (ACTION_CHAIN_CHECK_TURN, ACTION_CHAIN_SETTLE_TURN)


CONFIGURABLE_ACTION_CHAIN_SCHEMA = (
    ACTION_CHAIN_SCHEMA[0],
    action_node_table("action_chain_nodes", configurable=True),
    *ACTION_CHAIN_SCHEMA[2:],
)
CONFIGURABLE_ACTION_CHAIN_TRIGGERS = (
    ACTION_CHAIN_CHECK_TURN.replace(
        "AND d.instance_id = NEW.instance_id",
        "AND d.instance_id = NEW.instance_id AND d.execution_generation = NEW.execution_generation",
    ),
    ACTION_CHAIN_SETTLE_TURN.replace(
        "kind, error_code", "kind, error_code, execution_generation"
    ).replace("NEW.error", "NEW.error, OLD.execution_generation"),
)
CONTROLLED_ACTION_CHAIN_SCHEMA = (
    ACTION_CHAIN_SCHEMA[0],
    action_node_table("action_chain_nodes", configurable=True, controlled=True),
    *ACTION_CHAIN_SCHEMA[2:],
)
CONTROLLED_ACTION_CHAIN_TRIGGERS = (
    CONFIGURABLE_ACTION_CHAIN_TRIGGERS[0],
    CONFIGURABLE_ACTION_CHAIN_TRIGGERS[1].replace(
        "OLD.state = 'processing'", "OLD.state IN ('processing', 'paused', 'resume_queued')"
    ),
)
SUMMARIZED_ACTION_CHAIN_SCHEMA = (
    ACTION_CHAIN_SCHEMA[0],
    action_node_table("action_chain_nodes", configurable=True, controlled=True, summarized=True),
    *ACTION_CHAIN_SCHEMA[2:],
)


def upgrade_controlled_action_chain(db: sqlite3.Connection, *, summarized: bool = False) -> None:
    """保留所有原节点，允许在一次轮次续跑时追加领取记录。"""
    db.execute(
        action_node_table(
            "action_chain_nodes_new", configurable=True, controlled=True, summarized=summarized
        )
    )
    columns = (
        "sequence, node_id, session_id, branch_id, parent_node_id, turn_id, instance_id, "
        "kind, recorded_at, call_id, tool_name, error_code, execution_generation"
    )
    db.execute(
        f"INSERT INTO action_chain_nodes_new ({columns}) SELECT {columns} FROM action_chain_nodes"
    )
    db.execute("DROP TABLE action_chain_nodes")
    db.execute("ALTER TABLE action_chain_nodes_new RENAME TO action_chain_nodes")
    for statement in CONTROLLED_ACTION_CHAIN_SCHEMA[2:]:
        db.execute(statement)
    for statement in CONTROLLED_ACTION_CHAIN_TRIGGERS:
        db.execute(statement)


def reserve_main(db: sqlite3.Connection, session_id: str) -> str:
    """在调用者的事务内分配会话主分支地址。"""
    if not db.in_transaction:
        raise RuntimeError("主分支必须在事务内分配")
    row = db.execute(
        "SELECT branch_id FROM action_chain_branches WHERE session_id = ? AND name = 'main'",
        (session_id,),
    ).fetchone()
    if row is not None:
        return row[0]
    branch_id = uuid4().hex
    db.execute(
        "INSERT INTO action_chain_branches (branch_id, session_id, name) VALUES (?, ?, 'main')",
        (branch_id, session_id),
    )
    return branch_id


def ensure_main_root(db: sqlite3.Connection, session_id: str) -> tuple[str, str]:
    """取得或建立主分支链头，沿用已经分配的地址。"""
    branch_id = reserve_main(db, session_id)
    (head,) = db.execute(
        "SELECT head_node_id FROM action_chain_branches WHERE branch_id = ?", (branch_id,)
    ).fetchone()
    if head is None:
        head = uuid4().hex
        db.execute(
            "INSERT INTO action_chain_nodes (node_id, session_id, branch_id, kind) "
            "VALUES (?, ?, ?, 'root')",
            (head, session_id, branch_id),
        )
    return branch_id, head


def upgrade_action_chain(db: sqlite3.Connection) -> None:
    """保留原节点和父边，允许配置提交并标记首次领取代次。"""
    db.execute("DROP TRIGGER action_chain_settle_turn")
    db.execute(action_node_table("action_chain_nodes_new", configurable=True))
    db.execute("""
        INSERT INTO action_chain_nodes_new (
            sequence, node_id, session_id, branch_id, parent_node_id, turn_id, instance_id,
            kind, recorded_at, call_id, tool_name, error_code, execution_generation
        )
        SELECT sequence, node_id, session_id, branch_id, parent_node_id, turn_id, instance_id,
               kind, recorded_at, call_id, tool_name, error_code, (turn_id IS NOT NULL)
        FROM action_chain_nodes
    """)
    db.execute("DROP TABLE action_chain_nodes")
    db.execute("ALTER TABLE action_chain_nodes_new RENAME TO action_chain_nodes")
    for statement in ACTION_CHAIN_SCHEMA[2:]:
        db.execute(statement)
    for statement in CONFIGURABLE_ACTION_CHAIN_TRIGGERS:
        db.execute(statement)
