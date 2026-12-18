"""轮次内派生所需的可见模型回执与历史快照。"""

import sqlite3

BRANCH_FORK_SCHEMA = (
    """
    CREATE TABLE action_model_replies (
        node_id TEXT PRIMARY KEY,
        text TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE action_fork_history (
        branch_id TEXT NOT NULL REFERENCES action_chain_branches(branch_id),
        node_id TEXT NOT NULL,
        history TEXT NOT NULL,
        PRIMARY KEY (branch_id, node_id)
    )
    """,
)


def upgrade_branch_fork(db: sqlite3.Connection) -> None:
    """保留 v28 的证据，将引用从热表外键提升为原节点地址。"""
    tables = (
        ("action_model_replies", "node_id, text"),
        ("action_fork_history", "branch_id, node_id, history"),
    )
    for (table, columns), ddl in zip(tables, BRANCH_FORK_SCHEMA, strict=True):
        if any(
            row[2] == "action_chain_nodes"
            for row in db.execute(f"PRAGMA foreign_key_list({table})")
        ):
            temporary = f"{table}_new"
            db.execute(ddl.replace(f"CREATE TABLE {table} (", f"CREATE TABLE {temporary} ("))
            db.execute(f"INSERT INTO {temporary} ({columns}) SELECT {columns} FROM {table}")
            db.execute(f"DROP TABLE {table}")
            db.execute(f"ALTER TABLE {temporary} RENAME TO {table}")
        else:
            db.execute(ddl.replace("CREATE TABLE ", "CREATE TABLE IF NOT EXISTS ", 1))
