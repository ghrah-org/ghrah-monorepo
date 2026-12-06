"""本地 Workspace 的位置解析与 Project 挂载管理。"""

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
    FILE,
    bump_revision,
    current_revision,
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
        roots: list[str],
        protected: list[str] | None = None,
        *,
        project_data_root: Path | None = None,
    ) -> None:
        if not isinstance(roots, list) or any(not isinstance(root, str) for root in roots):
            raise ValueError("workspace_roots 必须是目录列表")
        protected = [] if protected is None else protected
        if not isinstance(protected, list) or any(not isinstance(root, str) for root in protected):
            raise ValueError("workspace_protected_roots 必须是目录列表")
        self._db = db
        self._project_data_root = project_data_root or project_data_base(db)
        self._roots = tuple(Path(root).resolve(strict=True) for root in roots)
        database = Path(db.execute("PRAGMA database_list").fetchone()["file"])
        self.protected = (
            self._project_data_root,
            database,
            database.with_suffix(".lock"),
            Path(str(database) + "-wal"),
            Path(str(database) + "-shm"),
            *(Path(root).expanduser().resolve() for root in protected),
        )
        if any(not root.is_dir() for root in self._roots):
            raise ValueError("Workspace 根必须是目录")

    @property
    def allowed_roots(self) -> tuple[Path, ...]:
        """返回启动时经校验的允许目录根。"""
        return self._roots

    def open(
        self, project_id: str, *, writable: bool = False
    ) -> AbstractContextManager[sqlite3.Connection]:
        """打开 Project 对应的 Workspace 存储。"""
        return open_workspace(self._db, project_id, base=self._project_data_root, writable=writable)

    def location(self, path: str) -> Path:
        """取得部署允许的本地目录，并排除组件内部数据。"""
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
        if not any(location.is_relative_to(root) for root in self._roots):
            raise WorkspacePathError(
                "WORKSPACE_PATH_OUTSIDE_ROOTS", "目录不在发行版允许的 Workspace 根内"
            )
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

    def _view(self, project_id: str, row: sqlite3.Row, number: int) -> dict:
        return {
            **dict(row),
            "project_id": project_id,
            "is_default": bool(row["is_default"]),
            "available": self.available(row["path"]),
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
        include_roots: bool = False,
    ) -> dict:
        """分页读取项目挂载及修订，按需报告允许关联的目录根。"""
        after, count = page_args(cursor, limit)
        if type(include_roots) is not bool:
            raise SubjectError("INVALID_ARGUMENT", "目录范围选项无效")
        with self.open(project_id) as db:
            number = current_revision(db)
            rows = db.execute(
                "SELECT * FROM mounts WHERE workspace_id > ? ORDER BY workspace_id LIMIT ?",
                (after, count),
            )
            items = [self._view(project_id, row, number) for row in rows]
            for item in items:
                del item["revision"]
            result = {**page(items, limit, "workspace_id"), "revision": number}
            if include_roots:
                result["allowed_roots"] = list(dict.fromkeys(map(str, self._roots)))
            return result

    def get(self, *, project_id: str, workspace_id: str) -> dict:
        """读取一条项目挂载和用于条件写的项目挂载修订。"""
        with self.open(project_id) as db:
            return self._view(project_id, self._require(db, workspace_id), current_revision(db))

    def private_paths(self, project_id: str, mounted: set[Path]) -> tuple[Path, ...]:
        """收集其他项目独占的目录，防止宽挂载间接暴露其子目录。"""
        private = set()
        for project in self._db.execute(
            "SELECT project_id FROM projects WHERE project_id != ?", (project_id,)
        ):
            other = project["project_id"]
            if (self._project_data_root / other / FILE).exists():
                with self.open(other) as db:
                    private.update(
                        Path(row["path"]) for row in db.execute("SELECT path FROM mounts")
                    )
            else:
                rows = self._db.execute(
                    """SELECT w.path FROM workspaces w
                    JOIN project_workspaces m USING (workspace_id)
                    WHERE m.project_id = ?""",
                    (other,),
                )
                private.update(Path(row["path"]) for row in rows)
        return tuple(sorted(private - mounted))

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
        if not isinstance(path, str):
            raise SubjectError("INVALID_ARGUMENT", "Workspace 路径无效")
        with self.open(project_id, writable=True) as db:

            def insert() -> dict:
                revision(expected_revision, current_revision(db))
                canonical = str(self.location(path))
                if db.execute("SELECT 1 FROM mounts WHERE path = ?", (canonical,)).fetchone():
                    raise SubjectError("CONFLICT", "该目录已挂载到此项目")
                # 全局登记只分配稳定目录 ID。挂载和幂等回执在项目库中一同提交。
                self._db.execute(
                    "INSERT INTO workspaces VALUES (?, ?) ON CONFLICT (path) DO NOTHING",
                    (uuid4().hex, canonical),
                )
                workspace_id = self._db.execute(
                    "SELECT workspace_id FROM workspaces WHERE path = ?", (canonical,)
                ).fetchone()[0]
                db.execute(
                    "INSERT INTO mounts VALUES (?, ?, ?, NOT EXISTS (SELECT 1 FROM mounts))",
                    (workspace_id, canonical, name),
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
                },
                insert,
            )

    def update(
        self, *, project_id: str, workspace_id: str, expected_revision: int, name: str
    ) -> Write:
        """修改该项目内的 Workspace 名称。"""
        name = text(name, 160)
        with self.open(project_id, writable=True) as db, transaction(db):
            number = current_revision(db)
            revision(expected_revision, number)
            old = self._require(db, workspace_id)
            if old["name"] == name:
                return Write(self._view(project_id, old, number), False)
            db.execute("UPDATE mounts SET name = ? WHERE workspace_id = ?", (name, workspace_id))
            return Write(
                self._view(project_id, self._require(db, workspace_id), bump_revision(db)), True
            )

    def _choose_default(self, db: sqlite3.Connection, workspace_id: str | None) -> bool:
        if workspace_id is not None:
            row = self._require(db, workspace_id)
            if not self.available(row["path"]):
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
            db.execute("DELETE FROM mounts WHERE workspace_id = ?", (workspace_id,))
            if replacement_id is not None:
                self._choose_default(db, replacement_id)
            return Write({"workspace_id": workspace_id, "revision": bump_revision(db)}, True)
