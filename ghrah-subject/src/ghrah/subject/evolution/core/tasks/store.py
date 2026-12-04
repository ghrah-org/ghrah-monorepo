# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""任务状态库。

只存运行事实，不存包内容；写路径只有本模块。数据库路径由 ``TaskLayout`` 给出。
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

from ghrah.subject.evolution.core.domain.errors import TaskNotFoundError, TaskStateError
from ghrah.subject.evolution.core.domain.models import (
    SUBTASK_STATUSES,
    TASK_STATUSES,
    SubtaskRecord,
    TaskRecord,
)

__all__ = ["TaskStore"]

_SCHEMA = """
CREATE TABLE IF NOT EXISTS tasks (
  task_id TEXT PRIMARY KEY,
  ability_full_name TEXT NOT NULL,
  base_version TEXT NOT NULL,
  base_digest TEXT NOT NULL,
  pool_sha256 TEXT NOT NULL,
  report_sha256 TEXT NOT NULL,
  status TEXT NOT NULL,
  created_at TEXT NOT NULL,
  started_at TEXT,
  finished_at TEXT,
  running_since TEXT,
  result_version TEXT,
  error_code TEXT
);
CREATE TABLE IF NOT EXISTS subtasks (
  task_id TEXT NOT NULL,
  member_key TEXT NOT NULL,
  member_type TEXT NOT NULL,
  member_sha256 TEXT NOT NULL,
  status TEXT NOT NULL,
  run_dir TEXT NOT NULL,
  attempts INTEGER NOT NULL DEFAULT 0,
  last_error TEXT,
  PRIMARY KEY (task_id, member_key)
);
"""

_TASK_FIELDS = frozenset(
    {
        "status",
        "started_at",
        "finished_at",
        "running_since",
        "result_version",
        "error_code",
    }
)
_SUBTASK_FIELDS = frozenset({"status", "attempts", "last_error", "run_dir"})


class TaskStore:
    """``evolution.db`` 的只读写入口。"""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path).expanduser().resolve()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._connection = sqlite3.connect(self.path)
        self._connection.row_factory = sqlite3.Row
        self._connection.executescript(_SCHEMA)
        self._connection.commit()

    def __enter__(self) -> TaskStore:
        return self

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        self.close()

    def close(self) -> None:
        self._connection.close()

    def create_task(self, record: TaskRecord) -> TaskRecord:
        """写入新任务；重复 task_id 视为状态冲突。"""
        self._check_status(record.status)
        try:
            self._connection.execute(
                "insert into tasks (task_id, ability_full_name, base_version, base_digest, "
                "pool_sha256, report_sha256, status, created_at, started_at, finished_at, "
                "running_since, result_version, error_code) "
                "values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    record.task_id,
                    record.ability_full_name,
                    record.base_version,
                    record.base_digest,
                    record.pool_sha256,
                    record.report_sha256,
                    record.status,
                    record.created_at,
                    record.started_at,
                    record.finished_at,
                    record.running_since,
                    record.result_version,
                    record.error_code,
                ),
            )
            self._connection.commit()
        except sqlite3.IntegrityError as exc:
            raise TaskStateError(f"任务已存在: {record.task_id}") from exc
        return record

    def get_task(self, task_id: str) -> TaskRecord:
        """按 id 取任务；不存在抛 ``TaskNotFoundError``。"""
        row = self._connection.execute(
            "select * from tasks where task_id = ?", (task_id,)
        ).fetchone()
        if row is None:
            raise TaskNotFoundError(f"任务不存在: {task_id}")
        return _task(row)

    def list_tasks(self) -> tuple[TaskRecord, ...]:
        """按创建时间升序列出任务。"""
        rows = self._connection.execute(
            "select * from tasks order by created_at, task_id"
        ).fetchall()
        return tuple(_task(row) for row in rows)

    def update_task(self, task_id: str, **fields: str | None) -> TaskRecord:
        """更新运行事实；只允许白名单字段。"""
        unknown = set(fields) - _TASK_FIELDS
        if unknown:
            raise TaskStateError(f"不允许更新任务字段: {', '.join(sorted(unknown))}")
        if not fields:
            raise TaskStateError("没有可更新的任务字段")
        if "status" in fields:
            self._check_status(fields["status"])
        assignments = ", ".join(f"{key} = ?" for key in fields)
        values = [fields[key] for key in fields]
        cursor = self._connection.execute(
            f"update tasks set {assignments} where task_id = ?",
            (*values, task_id),
        )
        if cursor.rowcount == 0:
            raise TaskNotFoundError(f"任务不存在: {task_id}")
        self._connection.commit()
        return self.get_task(task_id)

    def enqueue_task(self, task_id: str) -> bool:
        """原子地把 created 任务放入待执行队列；重复入队返回 False。"""
        cursor = self._connection.execute(
            "update tasks set status = 'queued' where task_id = ? and status = 'created'",
            (task_id,),
        )
        self._connection.commit()
        return cursor.rowcount == 1

    def claim_task(self, task_id: str, *, started_at: str) -> bool:
        """原子领取 queued 任务；并发 worker 只有一个能成功。"""
        cursor = self._connection.execute(
            "update tasks set status = 'ingesting', started_at = ? "
            "where task_id = ? and status = 'queued'",
            (started_at, task_id),
        )
        self._connection.commit()
        return cursor.rowcount == 1

    def reset_failed_task(self, task_id: str) -> bool:
        """把 failed 任务清回 created；同时清空旧子任务，供原地重试。"""
        cursor = self._connection.execute(
            "update tasks set status = 'created', started_at = null, finished_at = null, "
            "running_since = null, result_version = null, error_code = null "
            "where task_id = ? and status = 'failed'",
            (task_id,),
        )
        if cursor.rowcount != 1:
            self._connection.commit()
            return False
        self._connection.execute("delete from subtasks where task_id = ?", (task_id,))
        self._connection.commit()
        return True

    def create_subtask(self, record: SubtaskRecord) -> SubtaskRecord:
        """写入成员子任务；同一任务同一成员只允许一行。"""
        self._check_subtask_status(record.status)
        try:
            self._connection.execute(
                "insert into subtasks (task_id, member_key, member_type, member_sha256, "
                "status, run_dir, attempts, last_error) values (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    record.task_id,
                    record.member_key,
                    record.member_type,
                    record.member_sha256,
                    record.status,
                    record.run_dir,
                    record.attempts,
                    record.last_error,
                ),
            )
            self._connection.commit()
        except sqlite3.IntegrityError as exc:
            raise TaskStateError(f"子任务已存在: {record.task_id}/{record.member_key}") from exc
        return record

    def list_subtasks(self, task_id: str) -> tuple[SubtaskRecord, ...]:
        """列出任务的成员子任务，按成员键排序。"""
        rows = self._connection.execute(
            "select * from subtasks where task_id = ? order by member_key",
            (task_id,),
        ).fetchall()
        return tuple(_subtask(row) for row in rows)

    def get_subtask(self, task_id: str, member_key: str) -> SubtaskRecord:
        """按任务与成员键取子任务。"""
        row = self._connection.execute(
            "select * from subtasks where task_id = ? and member_key = ?",
            (task_id, member_key),
        ).fetchone()
        if row is None:
            raise TaskNotFoundError(f"子任务不存在: {task_id}/{member_key}")
        return _subtask(row)

    def update_subtask(
        self,
        task_id: str,
        member_key: str,
        **fields: str | int | None,
    ) -> SubtaskRecord:
        """更新子任务运行事实。"""
        unknown = set(fields) - _SUBTASK_FIELDS
        if unknown:
            raise TaskStateError(f"不允许更新子任务字段: {', '.join(sorted(unknown))}")
        if not fields:
            raise TaskStateError("没有可更新的子任务字段")
        if "status" in fields:
            self._check_subtask_status(str(fields["status"]))
        assignments = ", ".join(f"{key} = ?" for key in fields)
        values = [fields[key] for key in fields]
        cursor = self._connection.execute(
            f"update subtasks set {assignments} where task_id = ? and member_key = ?",
            (*values, task_id, member_key),
        )
        if cursor.rowcount == 0:
            raise TaskNotFoundError(f"子任务不存在: {task_id}/{member_key}")
        self._connection.commit()
        row = self._connection.execute(
            "select * from subtasks where task_id = ? and member_key = ?",
            (task_id, member_key),
        ).fetchone()
        assert row is not None
        return _subtask(row)

    @staticmethod
    def _check_status(status: str) -> None:
        if status not in TASK_STATUSES:
            raise TaskStateError(f"未知任务状态: {status}")

    @staticmethod
    def _check_subtask_status(status: str) -> None:
        if status not in SUBTASK_STATUSES:
            raise TaskStateError(f"未知子任务状态: {status}")


def _task(row: sqlite3.Row) -> TaskRecord:
    return TaskRecord(
        task_id=str(row["task_id"]),
        ability_full_name=str(row["ability_full_name"]),
        base_version=str(row["base_version"]),
        base_digest=str(row["base_digest"]),
        pool_sha256=str(row["pool_sha256"]),
        report_sha256=str(row["report_sha256"]),
        status=str(row["status"]),
        created_at=str(row["created_at"]),
        started_at=row["started_at"],
        finished_at=row["finished_at"],
        running_since=row["running_since"],
        result_version=row["result_version"],
        error_code=row["error_code"],
    )


def _subtask(row: sqlite3.Row) -> SubtaskRecord:
    return SubtaskRecord(
        task_id=str(row["task_id"]),
        member_key=str(row["member_key"]),
        member_type=str(row["member_type"]),
        member_sha256=str(row["member_sha256"]),
        status=str(row["status"]),
        run_dir=str(row["run_dir"]),
        attempts=int(row["attempts"]),
        last_error=row["last_error"],
    )
