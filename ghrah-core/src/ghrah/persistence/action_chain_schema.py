"""Agent 分支与冷热节点共用的父边约束。"""

import sqlite3
from uuid import uuid4

ACTION_CHAIN_SCHEMA = (
    """
    CREATE TABLE action_chain_branches (
        branch_id TEXT PRIMARY KEY,
        agent_id TEXT NOT NULL REFERENCES agents(agent_id),
        name TEXT NOT NULL,
        head_node_id TEXT,
        head_recorded_at TEXT,
        display_name TEXT,
        archived INTEGER NOT NULL DEFAULT 0 CHECK (archived IN (0, 1)),
        project_id TEXT,
        room_id TEXT,
        room_default INTEGER NOT NULL DEFAULT 0 CHECK (room_default IN (0, 1)),
        UNIQUE (agent_id, name),
        UNIQUE (agent_id, branch_id),
        CHECK ((project_id IS NULL) = (room_id IS NULL)),
        CHECK (room_default = 0 OR room_id IS NOT NULL)
    )
    """,
    """
    CREATE TABLE action_chain_nodes (
        sequence INTEGER PRIMARY KEY AUTOINCREMENT,
        node_id TEXT NOT NULL UNIQUE,
        agent_id TEXT NOT NULL,
        branch_id TEXT NOT NULL,
        parent_node_id TEXT,
        turn_id TEXT REFERENCES turns(turn_id),
        instance_id TEXT REFERENCES agent_runs(instance_id),
        kind TEXT NOT NULL CHECK (kind IN (
            'root', 'turn_started', 'model_requested', 'model_replied',
            'tool_requested', 'tool_returned', 'turn_completed', 'turn_failed',
            'turn_interrupted', 'configuration_changed', 'summary_adopted', 'turn_resumed'
        )),
        recorded_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
        call_id TEXT,
        tool_name TEXT,
        error_code TEXT,
        execution_generation INTEGER NOT NULL DEFAULT 0 CHECK (execution_generation >= 0),
        FOREIGN KEY (agent_id, branch_id) REFERENCES action_chain_branches(agent_id, branch_id),
        CHECK ((kind = 'root') = (parent_node_id IS NULL)),
        CHECK ((kind IN ('root', 'configuration_changed', 'summary_adopted')) = (turn_id IS NULL)),
        CHECK ((kind IN ('root', 'configuration_changed', 'summary_adopted'))
               = (instance_id IS NULL))
    )
    """,
    """CREATE INDEX branches_by_room
       ON action_chain_branches (agent_id, project_id, room_id, branch_id)""",
    """CREATE UNIQUE INDEX branch_room_initial ON action_chain_branches
       (agent_id, project_id, room_id) WHERE room_default = 1""",
    "CREATE UNIQUE INDEX action_chain_root ON action_chain_nodes(agent_id) WHERE kind = 'root'",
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
        UPDATE action_chain_branches
        SET head_node_id = NEW.node_id, head_recorded_at = NEW.recorded_at
        WHERE branch_id = NEW.branch_id;
    END
    """,
)


def reserve_main(db: sqlite3.Connection, agent_id: str) -> str:
    """在调用者的事务内分配Agent 的主分支地址。"""
    if not db.in_transaction:
        raise RuntimeError("主分支必须在事务内分配")
    row = db.execute(
        "SELECT branch_id FROM action_chain_branches WHERE agent_id = ? AND name = 'main'",
        (agent_id,),
    ).fetchone()
    if row is not None:
        return row[0]
    branch_id = uuid4().hex
    db.execute(
        "INSERT INTO action_chain_branches (branch_id, agent_id, name) VALUES (?, ?, 'main')",
        (branch_id, agent_id),
    )
    return branch_id


def ensure_main_root(db: sqlite3.Connection, agent_id: str) -> tuple[str, str]:
    """取得或建立主分支链头，沿用已经分配的地址。"""
    branch_id = reserve_main(db, agent_id)
    (head,) = db.execute(
        "SELECT head_node_id FROM action_chain_branches WHERE branch_id = ?", (branch_id,)
    ).fetchone()
    if head is None:
        head = uuid4().hex
        db.execute(
            "INSERT INTO action_chain_nodes (node_id, agent_id, branch_id, kind) "
            "VALUES (?, ?, ?, 'root')",
            (head, agent_id, branch_id),
        )
    return branch_id, head
