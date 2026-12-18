"""分支展示元数据与写入边界。"""

import sqlite3

from ghrah_core.legacy.errors import CoreError


def require_writable_branch(db: sqlite3.Connection, branch_id: str) -> None:
    """拒绝向保留历史的已归档分支写入。"""
    row = db.execute(
        "SELECT archived FROM action_chain_branches WHERE branch_id = ?", (branch_id,)
    ).fetchone()
    if row is None:
        raise CoreError("BRANCH_NOT_FOUND", "投递分支不存在")
    if row["archived"]:
        raise CoreError("BRANCH_ARCHIVED", "分支已归档")
