"""项目目录在 Subject 主库中的读取、条件写入与幂等回执。"""

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager

from ..results import StorageError, SubjectError
from ..storage import once, transaction
from .models import DEFAULT_ON_RESTART, Project
from .ports import Decision

_COLUMNS = "project_id, name, description, archived, revision, on_restart"


@contextmanager
def _storage_errors() -> Iterator[None]:
    try:
        yield
    except sqlite3.Error as exc:
        raise StorageError("项目数据操作失败") from exc


def _record(row: sqlite3.Row | dict) -> Project:
    return Project(
        project_id=row["project_id"],
        name=row["name"],
        description=row["description"],
        archived=bool(row["archived"]),
        revision=row["revision"],
        on_restart=row["on_restart"],
    )


def _read(db: sqlite3.Connection, project_id: str) -> Project:
    row = db.execute(
        f"SELECT {_COLUMNS} FROM projects WHERE project_id = ?", (project_id,)
    ).fetchone()
    if row is None:
        raise SubjectError("NOT_FOUND", "项目不存在")
    return _record(row)


class SQLiteProjectReader:
    """复用调用方的连接和当前事务，不自行开启写事务。"""

    def __init__(self, db: sqlite3.Connection) -> None:
        self._db = db

    def read(self, project_id: str) -> Project:
        """读取单个项目。"""
        with _storage_errors():
            return _read(self._db, project_id)

    def scan(self, after: str, count: int, include_archived: bool) -> list[Project]:
        """读取按项目 ID 排序的候选页。"""
        with _storage_errors():
            rows = self._db.execute(
                f"""SELECT {_COLUMNS} FROM projects WHERE project_id > ? AND (? OR NOT archived)
                    ORDER BY project_id LIMIT ?""",
                (after, include_archived, count),
            )
            return [_record(row) for row in rows]

    def other_ids(self, project_id: str) -> tuple[str, ...]:
        """读取其他项目的全部标识，供跨项目目录隔离检查使用。"""
        with _storage_errors():
            rows = self._db.execute(
                "SELECT project_id FROM projects WHERE project_id != ?", (project_id,)
            )
            return tuple(row["project_id"] for row in rows)


class SQLiteProjectWriter:
    """在主库的单次写事务内提交完整命令。"""

    def __init__(self, db: sqlite3.Connection) -> None:
        self._db = db

    def create_once(
        self, principal: str, request_id: str, candidate: Project
    ) -> tuple[Project, bool]:
        """首次创建与回执一起提交，重放使用旧回执而非当前项目。"""

        def insert() -> dict:
            self._db.execute(
                f"""INSERT INTO projects ({_COLUMNS})
                    VALUES (?, ?, ?, ?, ?, ?)""",
                (
                    candidate.project_id,
                    candidate.name,
                    candidate.description,
                    candidate.archived,
                    candidate.revision,
                    candidate.on_restart,
                ),
            )
            return candidate.view()

        with _storage_errors():
            receipt = once(
                self._db,
                principal,
                "project_create",
                request_id,
                {"name": candidate.name, "description": candidate.description},
                insert,
            )
        return _record({"on_restart": DEFAULT_ON_RESTART, **receipt.value}), receipt.changed

    def change(self, project_id: str, decide: Decision) -> tuple[Project, bool]:
        """先取得写锁再读取并执行决策，按原修订写回。"""
        with _storage_errors(), transaction(self._db):
            old = _read(self._db, project_id)
            updated = decide(old)
            if updated == old:
                return old, False
            result = self._db.execute(
                """UPDATE projects SET name = ?, description = ?, on_restart = ?,
                       archived = ?, revision = ? WHERE project_id = ? AND revision = ?""",
                (
                    updated.name,
                    updated.description,
                    updated.on_restart,
                    updated.archived,
                    updated.revision,
                    project_id,
                    old.revision,
                ),
            )
            if result.rowcount != 1:
                raise SubjectError("REVISION_CONFLICT", "记录已变化，请刷新后重试")
            return updated, True
