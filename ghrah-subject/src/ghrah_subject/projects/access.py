"""为现有子资源装配与当前事务共享连接的项目查询。"""

from typing import TYPE_CHECKING

from .queries import ProjectQueries, ProjectStatus

if TYPE_CHECKING:
    import sqlite3


def project_queries(db: sqlite3.Connection) -> ProjectQueries:
    """使用现有连接查询，保留调用方事务内的项目可见性。"""
    from .sqlite import SQLiteProjectReader

    return ProjectQueries(SQLiteProjectReader(db))


def require_project(
    db: sqlite3.Connection, project_id: str, *, writable: bool = False
) -> ProjectStatus:
    """核对项目存在与可写性，仅交付子资源需要的项目状态。"""
    return project_queries(db).status(project_id, writable=writable)
