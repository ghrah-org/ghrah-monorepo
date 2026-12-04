"""项目目录、元数据和归档状态。"""

import sqlite3
from uuid import uuid4

from .storage import SubjectError, Write, once, transaction
from .validation import PAGE_SIZE, page, page_args, request_key, resource_id, revision, text

DEFAULT_ON_RESTART = "resume"
RESTART_POLICIES = (DEFAULT_ON_RESTART, "pause", "drop")


def require_project(
    db: sqlite3.Connection, project_id: str, *, writable: bool = False
) -> sqlite3.Row:
    """读取项目并在子资源写入时校验项目状态。"""
    row = db.execute(
        "SELECT * FROM projects WHERE project_id = ?", (resource_id(project_id),)
    ).fetchone()
    if row is None:
        raise SubjectError("NOT_FOUND", "项目不存在")
    if writable and row["archived"]:
        raise SubjectError("PROJECT_ARCHIVED", "请先恢复已归档的项目")
    return row


def _project(row: sqlite3.Row) -> dict:
    data = dict(row)
    del data["workspace_revision"]
    data["archived"] = bool(data["archived"])
    return data


class Projects:
    """Project 持久记录的应用服务。"""

    def __init__(self, db: sqlite3.Connection) -> None:
        self._db = db

    def list(
        self, *, cursor: str | None = None, limit: int = PAGE_SIZE, include_archived: bool = False
    ) -> dict:
        """按稳定游标分页列出项目。"""
        after, count = page_args(cursor, limit, include_archived)
        rows = self._db.execute(
            """
            SELECT * FROM projects WHERE project_id > ? AND (? OR NOT archived)
            ORDER BY project_id LIMIT ?
        """,
            (after, include_archived, count),
        )
        return page([_project(row) for row in rows], limit, "project_id")

    def get(self, *, project_id: str) -> dict:
        """读取项目的业务记录。"""
        return _project(require_project(self._db, project_id))

    def create(
        self, principal: str, /, *, request_id: str, name: str, description: str = ""
    ) -> Write:
        """幂等创建一个空项目。"""
        name, description = text(name, 160), text(description, 1600, empty=True)

        def insert() -> dict:
            project_id = uuid4().hex
            self._db.execute(
                "INSERT INTO projects (project_id, name, description) VALUES (?, ?, ?)",
                (project_id, name, description),
            )
            return self.get(project_id=project_id)

        receipt = once(
            self._db,
            principal,
            "project_create",
            request_key(request_id),
            {"name": name, "description": description},
            insert,
        )
        return Write({"on_restart": DEFAULT_ON_RESTART, **receipt.value}, receipt.changed)

    def update(
        self,
        *,
        project_id: str,
        expected_revision: int,
        name: str,
        description: str,
        on_restart: str | None = None,
    ) -> Write:
        """按修订更新项目展示与重启恢复策略。"""
        name, description = text(name, 160), text(description, 1600, empty=True)
        if on_restart is not None and on_restart not in RESTART_POLICIES:
            raise SubjectError("INVALID_ARGUMENT", "项目重启恢复策略无效")
        with transaction(self._db):
            old = require_project(self._db, project_id, writable=True)
            revision(expected_revision, old["revision"])
            policy = old["on_restart"] if on_restart is None else on_restart
            if (old["name"], old["description"], old["on_restart"]) == (name, description, policy):
                return Write(_project(old), False)
            self._db.execute(
                """
                UPDATE projects SET name = ?, description = ?, on_restart = ?,
                    revision = revision + 1 WHERE project_id = ?
            """,
                (name, description, policy, project_id),
            )
            return Write(self.get(project_id=project_id), True)

    def archive(self, *, project_id: str, expected_revision: int) -> Write:
        """归档项目并保留子资源。"""
        return self._set_archived(project_id, expected_revision, True)

    def restore(self, *, project_id: str, expected_revision: int) -> Write:
        """延用同一身份恢复项目。"""
        return self._set_archived(project_id, expected_revision, False)

    def _set_archived(self, project_id: str, expected: int, archived: bool) -> Write:
        with transaction(self._db):
            old = require_project(self._db, project_id)
            revision(expected, old["revision"])
            if bool(old["archived"]) == archived:
                return Write(_project(old), False)
            self._db.execute(
                """
                UPDATE projects SET archived = ?, revision = revision + 1 WHERE project_id = ?
            """,
                (archived, project_id),
            )
            return Write(self.get(project_id=project_id), True)
