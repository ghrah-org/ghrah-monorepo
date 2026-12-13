"""本地 Workspace 的位置解析与 Project 挂载管理。"""

import json
import sqlite3
from contextlib import AbstractContextManager
from pathlib import Path
from uuid import uuid4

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
from .workspace_store import (
    bump_revision,
    current_revision,
    directory_id,
    open_workspace,
    project_data_base,
)


class WorkspacePathError(SubjectError):
    """路径策略拒绝及供 Workspace 表单显示的具体原因。"""

    def __init__(self, reason: str, message: str) -> None:
        super().__init__("ACCESS_DENIED", message)
        self.reason = reason


class Workspaces:
    """持久化项目挂载，目录内容由用户管理。"""

    def __init__(
        self,
        db: sqlite3.Connection,
        protected: list[str] | None = None,
        *,
        project_data_root: Path | None = None,
    ) -> None:
        protected = [] if protected is None else protected
        if not isinstance(protected, list) or any(not isinstance(root, str) for root in protected):
            raise ValueError("workspace_protected_roots 必须是目录列表")
        self._db = db
        self._project_data_root = project_data_root or project_data_base(db)
        database = Path(db.execute("PRAGMA database_list").fetchone()["file"])
        self.protected = (
            self._project_data_root,
            database,
            database.with_suffix(".lock"),
            Path(str(database) + "-wal"),
            Path(str(database) + "-shm"),
            *(Path(root).expanduser().resolve() for root in protected),
        )

    def open(
        self, project_id: str, *, writable: bool = False
    ) -> AbstractContextManager[sqlite3.Connection]:
        """打开 Project 对应的 Workspace 存储。"""
        return open_workspace(self._db, project_id, base=self._project_data_root, writable=writable)

    def forget_agent(self, project_id: str, agent_id: str) -> None:
        """移除已退役 Agent 的工作目录和授权。"""
        with self.open(project_id) as db, transaction(db):
            if db.execute("DELETE FROM agents WHERE agent_id = ?", (agent_id,)).rowcount:
                bump_revision(db)

    def location(self, path: str) -> Path:
        """核定一个存在的本地目录，排除受保护的位置。"""
        if not isinstance(path, str) or not path or "\0" in path or len(path) > 4096:
            raise SubjectError("INVALID_ARGUMENT", "Workspace 路径无效")
        source = Path(path)
        if not source.is_absolute():
            raise SubjectError("INVALID_ARGUMENT", "请输入本地目录的绝对路径")
        try:
            path.encode("utf-8")
            location = source.resolve(strict=True)
            exists = location.is_dir()
        except UnicodeError as exc:
            raise SubjectError("INVALID_ARGUMENT", "Workspace 路径编码无效") from exc
        except (OSError, RuntimeError) as exc:
            raise SubjectError("WORKSPACE_UNAVAILABLE", "Workspace 目录不可用") from exc
        if not exists:
            raise SubjectError("WORKSPACE_UNAVAILABLE", "Workspace 路径必须是目录")
        if any(
            location.is_relative_to(root) or root.is_relative_to(location)
            for root in self.protected
        ):
            raise WorkspacePathError("WORKSPACE_PATH_PROTECTED", "目录与受保护的组件数据重叠")
        return location

    def available(self, path: str) -> bool:
        """校验已登记路径仍指向原有的规范位置。"""
        try:
            return str(self.location(path)) == path
        except SubjectError:
            return False

    def mounted(self, row: sqlite3.Row) -> bool:
        """核对挂载路径和首次登记时的本机目录身份。"""
        return (
            bool(row["directory_id"])
            and self.available(row["path"])
            and (directory_id(Path(row["path"])) == row["directory_id"])
        )

    def _view(self, project_id: str, row: sqlite3.Row, number: int) -> dict:
        return {
            "workspace_id": row["workspace_id"],
            "name": row["name"],
            "path": row["path"],
            "read_only": bool(row["read_only"]),
            "direct_create": bool(row["direct_create"]),
            "project_id": project_id,
            "is_default": bool(row["is_default"]),
            "available": self.mounted(row),
            "revision": number,
        }

    def _require(self, db: sqlite3.Connection, workspace_id: str) -> sqlite3.Row:
        row = db.execute(
            "SELECT * FROM mounts WHERE workspace_id = ?", (resource_id(workspace_id),)
        ).fetchone()
        if row is None:
            raise SubjectError("NOT_FOUND", "项目下没有该 Workspace 挂载")
        return row

    def list(
        self,
        *,
        project_id: str,
        cursor: str | None = None,
        limit: int = PAGE_SIZE,
    ) -> dict:
        """分页读取项目挂载及修订。"""
        after, count = page_args(cursor, limit)
        with self.open(project_id) as db:
            number = current_revision(db)
            rows = db.execute(
                "SELECT * FROM mounts WHERE workspace_id > ? ORDER BY workspace_id LIMIT ?",
                (after, count),
            )
            items = [self._view(project_id, row, number) for row in rows]
            for item in items:
                del item["revision"]
            return {**page(items, limit, "workspace_id"), "revision": number}

    def get(self, *, project_id: str, workspace_id: str) -> dict:
        """读取一条项目挂载和用于条件写的项目挂载修订。"""
        with self.open(project_id) as db:
            return self._view(project_id, self._require(db, workspace_id), current_revision(db))

    @staticmethod
    def _forget_roots(db: sqlite3.Connection, root: Path) -> None:
        # 授权旧格式仅记录绝对路径。解绑和重挂均须阻止旧路径恢复权限。
        for row in db.execute("SELECT * FROM agents").fetchall():
            roots = [json.loads(row[key]) for key in ("read_roots", "write_roots")]
            retained = [
                [path for path in paths if not Path(path).is_relative_to(root)] for paths in roots
            ]
            if retained != roots:
                db.execute(
                    "UPDATE agents SET read_roots = ?, write_roots = ? WHERE agent_id = ?",
                    (json.dumps(retained[0]), json.dumps(retained[1]), row["agent_id"]),
                )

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
        read_only: bool = False,
    ) -> Write:
        """为已有目录加上项目挂载，首个挂载成为默认。"""
        name = text(name, 160)
        revision_number(expected_revision)
        if not isinstance(path, str) or type(read_only) is not bool:
            raise SubjectError("INVALID_ARGUMENT", "Workspace 路径无效")
        with self.open(project_id, writable=True) as db:

            def insert() -> dict:
                revision(expected_revision, current_revision(db))
                root = self.location(path)
                for row in db.execute("SELECT path FROM mounts"):
                    other = Path(row["path"])
                    if root.is_relative_to(other) or other.is_relative_to(root):
                        raise SubjectError("CONFLICT", "同一项目的 Workspace 目录不能重复或嵌套")
                identity = directory_id(root)
                if identity is None:
                    raise SubjectError("WORKSPACE_UNAVAILABLE", "挂载目录不可用")
                workspace_id = uuid4().hex
                self._forget_roots(db, root)
                db.execute(
                    """INSERT INTO mounts
                    (workspace_id, path, name, is_default, read_only, directory_id)
                    VALUES (?, ?, ?, NOT EXISTS (SELECT 1 FROM mounts), ?, ?)""",
                    (workspace_id, str(root), name, read_only, identity),
                )
                return self._view(project_id, self._require(db, workspace_id), bump_revision(db))

            return once(
                db,
                principal,
                "workspace_attach",
                request_key(request_id),
                {
                    "project_id": project_id,
                    "expected_revision": expected_revision,
                    "name": name,
                    "path": path,
                    **({"read_only": True} if read_only else {}),
                },
                insert,
            )

    def update(
        self,
        *,
        project_id: str,
        workspace_id: str,
        expected_revision: int,
        name: str,
        read_only: bool | None = None,
        direct_create: bool | None = None,
    ) -> Write:
        """修改挂载名称、只读上限和新建文件策略，省略策略时保持原值。"""
        name = text(name, 160)
        with self.open(project_id, writable=True) as db, transaction(db):
            number = current_revision(db)
            revision(expected_revision, number)
            old = self._require(db, workspace_id)
            if read_only is None:
                read_only = bool(old["read_only"])
            if type(read_only) is not bool:
                raise SubjectError("INVALID_ARGUMENT", "Workspace 只读设置无效")
            if direct_create is None:
                direct_create = bool(old["direct_create"])
            if type(direct_create) is not bool:
                raise SubjectError("INVALID_ARGUMENT", "直接新建设置无效")
            if (old["name"], old["read_only"], old["direct_create"]) == (
                name,
                read_only,
                direct_create,
            ):
                return Write(self._view(project_id, old, number), False)
            db.execute(
                "UPDATE mounts SET name = ?, read_only = ?, direct_create = ? "
                "WHERE workspace_id = ?",
                (name, read_only, direct_create, workspace_id),
            )
            return Write(
                self._view(project_id, self._require(db, workspace_id), bump_revision(db)), True
            )

    def _choose_default(self, db: sqlite3.Connection, workspace_id: str | None) -> bool:
        if workspace_id is not None:
            row = self._require(db, workspace_id)
            if not self.mounted(row):
                raise SubjectError("WORKSPACE_UNAVAILABLE", "该挂载的目录不可用")
            if row["is_default"]:
                return False
        old = db.execute("UPDATE mounts SET is_default = 0 WHERE is_default = 1")
        if workspace_id is None:
            return bool(old.rowcount)
        db.execute("UPDATE mounts SET is_default = 1 WHERE workspace_id = ?", (workspace_id,))
        return True

    def set_default(
        self, *, project_id: str, workspace_id: str | None, expected_revision: int
    ) -> Write:
        """显式设置或清除项目的默认挂载。"""
        with self.open(project_id, writable=True) as db, transaction(db):
            number = current_revision(db)
            revision(expected_revision, number)
            changed = self._choose_default(db, workspace_id)
            return Write(
                {
                    "workspace_id": workspace_id,
                    "revision": bump_revision(db) if changed else number,
                },
                changed,
            )

    def detach(
        self,
        *,
        project_id: str,
        workspace_id: str,
        replacement_id: str | None,
        expected_revision: int,
    ) -> Write:
        """解除项目挂载，在同一事务内处理默认项。"""
        with self.open(project_id, writable=True) as db, transaction(db):
            revision(expected_revision, current_revision(db))
            old = self._require(db, workspace_id)
            if replacement_id is not None and (
                not old["is_default"] or replacement_id == workspace_id
            ):
                raise SubjectError("INVALID_ARGUMENT", "请为被解除的默认项选择其他挂载")
            self._forget_roots(db, Path(old["path"]))
            db.execute("DELETE FROM mounts WHERE workspace_id = ?", (workspace_id,))
            if replacement_id is not None:
                self._choose_default(db, replacement_id)
            return Write({"workspace_id": workspace_id, "revision": bump_revision(db)}, True)
