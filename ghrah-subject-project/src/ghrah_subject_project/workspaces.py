"""本地 Workspace 的位置解析与 Project 挂载管理。"""

import sqlite3
from pathlib import Path
from uuid import uuid4

from .projects import require_project
from .storage import SubjectError, Write, once, transaction
from .validation import (
    PAGE_SIZE,
    page,
    page_args,
    request_key,
    resource_id,
    revision,
    revision_number,
    text,
)

MOUNTS = """
SELECT m.project_id, m.workspace_id, m.name, m.is_default, w.path
FROM project_workspaces m JOIN workspaces w USING (workspace_id)
WHERE m.project_id = ?
"""


class Workspaces:
    """持久化项目挂载，目录内容由用户管理。"""

    def __init__(self, db: sqlite3.Connection, roots: list[str]) -> None:
        if not isinstance(roots, list) or any(not isinstance(root, str) for root in roots):
            raise ValueError("workspace_roots 必须是目录列表")
        self._db = db
        self._roots = tuple(Path(root).resolve(strict=True) for root in roots)
        if any(not root.is_dir() for root in self._roots):
            raise ValueError("Workspace 根必须是目录")

    def _location(self, path: str) -> Path:
        source = Path(path)
        if not source.is_absolute():
            raise SubjectError("INVALID_ARGUMENT", "请输入本地目录的绝对路径")
        try:
            location = source.resolve(strict=True)
            exists = location.is_dir()
        except (OSError, RuntimeError) as exc:
            raise SubjectError("WORKSPACE_UNAVAILABLE", "Workspace 目录不可用") from exc
        if not exists:
            raise SubjectError("WORKSPACE_UNAVAILABLE", "Workspace 路径必须是目录")
        if not any(location.is_relative_to(root) for root in self._roots):
            raise SubjectError("ACCESS_DENIED", "目录不在发行版允许的 Workspace 根内")
        return location

    def _view(self, row: sqlite3.Row) -> dict:
        try:
            available = str(self._location(row["path"])) == row["path"]
        except SubjectError:
            available = False
        return {**dict(row), "is_default": bool(row["is_default"]), "available": available}

    def _require(self, project_id: str, workspace_id: str) -> sqlite3.Row:
        row = self._db.execute(
            MOUNTS + " AND m.workspace_id = ?", (resource_id(project_id), resource_id(workspace_id))
        ).fetchone()
        if row is None:
            raise SubjectError("NOT_FOUND", "项目下没有该 Workspace 挂载")
        return row

    def _bump(self, project_id: str, number: int) -> int:
        current = number + 1
        self._db.execute(
            "UPDATE projects SET workspace_revision = ? WHERE project_id = ?", (current, project_id)
        )
        return current

    def list(self, *, project_id: str, cursor: str | None = None, limit: int = PAGE_SIZE) -> dict:
        """分页读取项目的 Workspace 及当前挂载修订。"""
        current = require_project(self._db, project_id)["workspace_revision"]
        after, count = page_args(cursor, limit)
        rows = self._db.execute(
            MOUNTS + " AND m.workspace_id > ? ORDER BY m.workspace_id LIMIT ?",
            (project_id, after, count),
        )
        return {
            **page([self._view(row) for row in rows], limit, "workspace_id"),
            "revision": current,
        }

    def get(self, *, project_id: str, workspace_id: str) -> dict:
        """读取一条项目挂载和用于条件写的项目挂载修订。"""
        current = require_project(self._db, project_id)["workspace_revision"]
        return {**self._view(self._require(project_id, workspace_id)), "revision": current}

    def attach(
        self,
        principal: str,
        /,
        *,
        request_id: str,
        project_id: str,
        expected_revision: int,
        name: str,
        path: str,
    ) -> Write:
        """为已有目录加上项目挂载，首个挂载成为默认。"""
        name = text(name, 160)
        revision_number(expected_revision)
        if not isinstance(path, str) or not path or "\0" in path or len(path) > 4096:
            raise SubjectError("INVALID_ARGUMENT", "Workspace 路径无效")
        try:
            path.encode("utf-8")
        except UnicodeError as exc:
            raise SubjectError("INVALID_ARGUMENT", "Workspace 路径编码无效") from exc

        def insert() -> dict:
            current = require_project(self._db, project_id, writable=True)["workspace_revision"]
            revision(expected_revision, current)
            canonical = str(self._location(path))
            self._db.execute(
                """
                INSERT INTO workspaces VALUES (?, ?) ON CONFLICT (path) DO NOTHING
            """,
                (uuid4().hex, canonical),
            )
            workspace_id = self._db.execute(
                "SELECT workspace_id FROM workspaces WHERE path = ?", (canonical,)
            ).fetchone()[0]
            added = self._db.execute(
                """
                INSERT INTO project_workspaces (project_id, workspace_id, name, is_default)
                VALUES (?, ?, ?, NOT EXISTS (
                    SELECT 1 FROM project_workspaces WHERE project_id = ?
                )) ON CONFLICT (project_id, workspace_id) DO NOTHING
            """,
                (project_id, workspace_id, name, project_id),
            )
            if not added.rowcount:
                raise SubjectError("CONFLICT", "该目录已挂载到此项目")
            self._bump(project_id, current)
            return self.get(project_id=project_id, workspace_id=workspace_id)

        return once(
            self._db,
            principal,
            "workspace_attach",
            request_key(request_id),
            {
                "project_id": resource_id(project_id),
                "expected_revision": expected_revision,
                "name": name,
                "path": path,
            },
            insert,
        )

    def update(
        self, *, project_id: str, workspace_id: str, expected_revision: int, name: str
    ) -> Write:
        """修改该项目内的 Workspace 名称。"""
        name = text(name, 160)
        with transaction(self._db):
            current = require_project(self._db, project_id, writable=True)["workspace_revision"]
            revision(expected_revision, current)
            old = self._require(project_id, workspace_id)
            if old["name"] == name:
                return Write({**self._view(old), "revision": current}, False)
            self._db.execute(
                """
                UPDATE project_workspaces SET name = ? WHERE project_id = ? AND workspace_id = ?
            """,
                (name, project_id, workspace_id),
            )
            self._bump(project_id, current)
            return Write(self.get(project_id=project_id, workspace_id=workspace_id), True)

    def _choose_default(self, project_id: str, workspace_id: str | None) -> bool:
        if workspace_id is not None:
            row = self._require(project_id, workspace_id)
            current = self._view(row)
            if not current["available"]:
                raise SubjectError("WORKSPACE_UNAVAILABLE", "该挂载的目录不可用")
            if current["is_default"]:
                return False
        old = self._db.execute(
            "UPDATE project_workspaces SET is_default = 0 WHERE project_id = ? AND is_default = 1",
            (project_id,),
        )
        if workspace_id is None:
            return bool(old.rowcount)
        self._db.execute(
            """
            UPDATE project_workspaces SET is_default = 1 WHERE project_id = ? AND workspace_id = ?
        """,
            (project_id, workspace_id),
        )
        return True

    def set_default(
        self, *, project_id: str, workspace_id: str | None, expected_revision: int
    ) -> Write:
        """显式设置或清除项目的默认挂载。"""
        with transaction(self._db):
            current = require_project(self._db, project_id, writable=True)["workspace_revision"]
            revision(expected_revision, current)
            changed = self._choose_default(project_id, workspace_id)
            if changed:
                current = self._bump(project_id, current)
            return Write({"workspace_id": workspace_id, "revision": current}, changed)

    def detach(
        self,
        *,
        project_id: str,
        workspace_id: str,
        replacement_id: str | None,
        expected_revision: int,
    ) -> Write:
        """解除项目挂载，在同一事务内处理默认项。"""
        with transaction(self._db):
            current = require_project(self._db, project_id, writable=True)["workspace_revision"]
            revision(expected_revision, current)
            old = self._require(project_id, workspace_id)
            if replacement_id is not None and (
                not old["is_default"] or replacement_id == workspace_id
            ):
                raise SubjectError("INVALID_ARGUMENT", "请为被解除的默认项选择其他挂载")
            self._db.execute(
                "DELETE FROM project_workspaces WHERE project_id = ? AND workspace_id = ?",
                (project_id, workspace_id),
            )
            if replacement_id is not None:
                self._choose_default(project_id, replacement_id)
            return Write(
                {
                    "workspace_id": workspace_id,
                    "revision": self._bump(project_id, current),
                },
                True,
            )
