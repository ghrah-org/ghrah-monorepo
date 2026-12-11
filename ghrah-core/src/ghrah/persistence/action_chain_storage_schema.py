"""全热节点表的稳定序号与独立轮次起点。"""

import sqlite3

from .action_chain_schema import (
    CONTROLLED_ACTION_CHAIN_TRIGGERS,
    SUMMARIZED_ACTION_CHAIN_SCHEMA,
    action_node_table,
)

_HOT_NODES = dict(configurable=True, controlled=True, summarized=True, durable_sequence=True)
_TURN_ORIGINS = """
CREATE TABLE action_chain_turn_origins (
    turn_id TEXT PRIMARY KEY REFERENCES turns(turn_id),
    session_id TEXT NOT NULL,
    branch_id TEXT NOT NULL,
    start_node_id TEXT NOT NULL UNIQUE,
    parent_node_id TEXT NOT NULL,
    FOREIGN KEY (session_id, branch_id) REFERENCES action_chain_branches(session_id, branch_id)
)
"""
_SAVE_ORIGIN = """
CREATE TRIGGER action_chain_save_origin AFTER INSERT ON action_chain_nodes
WHEN NEW.kind = 'turn_started'
BEGIN
    INSERT INTO action_chain_turn_origins
    VALUES (NEW.turn_id, NEW.session_id, NEW.branch_id, NEW.node_id, NEW.parent_node_id);
END
"""
_SETTLE_TURN = CONTROLLED_ACTION_CHAIN_TRIGGERS[1].replace(
    "JOIN action_chain_nodes n ON n.turn_id = t.turn_id AND n.kind = 'turn_started'",
    "JOIN action_chain_turn_origins n USING (turn_id)",
)
HOT_ACTION_CHAIN_SCHEMA = (
    SUMMARIZED_ACTION_CHAIN_SCHEMA[0],
    action_node_table("action_chain_nodes", **_HOT_NODES),
    *SUMMARIZED_ACTION_CHAIN_SCHEMA[2:],
    _TURN_ORIGINS,
    _SAVE_ORIGIN,
    CONTROLLED_ACTION_CHAIN_TRIGGERS[0],
    _SETTLE_TURN,
)

_COLUMNS = (
    "sequence, node_id, session_id, branch_id, parent_node_id, turn_id, instance_id, "
    "kind, recorded_at, call_id, tool_name, error_code, execution_generation"
)


def upgrade_action_chain_storage(db: sqlite3.Connection) -> None:
    """保留原节点与业务引用，建立高水位并回填已有轮次起点。"""
    invalid = db.execute("""
        SELECT node.node_id FROM action_chain_nodes node
        LEFT JOIN action_chain_nodes parent
            ON (parent.session_id, parent.node_id) = (node.session_id, node.parent_node_id)
        WHERE node.parent_node_id IS NOT NULL
            AND (parent.node_id IS NULL OR parent.sequence >= node.sequence)
        LIMIT 1
    """).fetchone()
    if invalid is not None:
        raise sqlite3.IntegrityError(f"ActionChain 节点 {invalid[0]} 的父边无效")
    for name in ("action_chain_settle_turn", "action_chain_save_origin"):
        db.execute(f"DROP TRIGGER IF EXISTS {name}")
    db.execute(action_node_table("action_chain_nodes_new", **_HOT_NODES))
    db.execute(
        f"INSERT INTO action_chain_nodes_new ({_COLUMNS}) SELECT {_COLUMNS} FROM action_chain_nodes"
    )
    db.execute("DROP TABLE action_chain_nodes")
    db.execute("ALTER TABLE action_chain_nodes_new RENAME TO action_chain_nodes")
    db.execute("DROP TABLE IF EXISTS action_chain_turn_origins")
    for statement in HOT_ACTION_CHAIN_SCHEMA[2:]:
        db.execute(statement)
    db.execute("""
        INSERT INTO action_chain_turn_origins
        SELECT turn_id, session_id, branch_id, node_id, parent_node_id
        FROM action_chain_nodes WHERE kind = 'turn_started'
    """)
