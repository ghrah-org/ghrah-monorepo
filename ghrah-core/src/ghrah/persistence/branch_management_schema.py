"""分支展示元数据与写入边界。"""

import sqlite3

from ghrah.errors import CoreError

BRANCH_DISPLAY = "display_name TEXT"
BRANCH_ARCHIVED = "archived INTEGER NOT NULL DEFAULT 0 CHECK (archived IN (0, 1))"
BRANCH_MANAGEMENT_SCHEMA = (
    f"ALTER TABLE action_chain_branches ADD COLUMN {BRANCH_DISPLAY}",
    f"ALTER TABLE action_chain_branches ADD COLUMN {BRANCH_ARCHIVED}",
    "CREATE UNIQUE INDEX IF NOT EXISTS action_branch_display_name ON action_chain_branches "
    "(session_id, COALESCE(display_name, name))",
)

BRANCH_BASE_SCHEMA = """
CREATE TABLE IF NOT EXISTS action_chain_branch_bases (
    branch_id TEXT PRIMARY KEY REFERENCES action_chain_branches(branch_id),
    base_node_id TEXT NOT NULL
)
"""


def upgrade_branch_management(db: sqlite3.Connection) -> None:
    """补齐分支管理字段及索引。"""
    fields = {row[1] for row in db.execute("PRAGMA table_info(action_chain_branches)")}
    for field, statement in zip(
        ("display_name", "archived"), BRANCH_MANAGEMENT_SCHEMA[:2], strict=True
    ):
        if field not in fields:
            db.execute(statement)
    db.execute(BRANCH_MANAGEMENT_SCHEMA[-1])
    db.execute(BRANCH_BASE_SCHEMA)


def require_writable_branch(db: sqlite3.Connection, branch_id: str) -> None:
    """拒绝向保留历史的已归档分支写入。"""
    row = db.execute(
        "SELECT archived FROM action_chain_branches WHERE branch_id = ?", (branch_id,)
    ).fetchone()
    if row is None:
        raise CoreError("BRANCH_NOT_FOUND", "投递分支不存在")
    if row["archived"]:
        raise CoreError("BRANCH_ARCHIVED", "分支已归档")
