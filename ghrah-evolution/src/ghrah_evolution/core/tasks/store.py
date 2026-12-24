# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""任务状态库。

全局一个 ``evolution.db``，保存任务管理、公共上下文、子任务与五个阶段的
中间态。任务目录、轨迹包、候选包和成员快照都不在这里落盘。
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ghrah_evolution.core.domain.errors import TaskNotFoundError, TaskStateError
from ghrah_evolution.core.domain.models import (
    StateRecord,
    StateView,
    SubtaskRecord,
    SubtaskView,
    TaskBundle,
    TaskContextRecord,
    TaskRecord,
)
from ghrah_evolution.core.tasks.store_rows import (
    context_from_row,
    state_from_row,
    subtask_from_row,
    summary_from_row,
    task_from_row,
)
from ghrah_evolution.core.tasks.store_schema import (
    SCHEMA,
    SCHEMA_VERSION,
    STAGE_ORDER,
    STAGE_RANK,
    SUBTASK_FIELDS,
    TASK_FIELDS,
    check_stage,
    check_state_status,
    check_subtask_status,
    check_task_status,
)

__all__ = ["TaskStore"]

_SCHEMA = SCHEMA
_STAGE_ORDER = STAGE_ORDER
_STAGE_RANK = STAGE_RANK
_TASK_FIELDS = TASK_FIELDS
_SUBTASK_FIELDS = SUBTASK_FIELDS
_task = task_from_row
_context = context_from_row
_state = state_from_row
_subtask = subtask_from_row
_summary = summary_from_row


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _json(value: Mapping[str, Any]) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _sha256(text: str) -> str:
    return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()


class TaskStore:
    """``evolution.db`` 的只读写入口。"""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path).expanduser().resolve()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._connection = sqlite3.connect(self.path, timeout=5.0)
        self._connection.row_factory = sqlite3.Row
        self._connection.execute("PRAGMA foreign_keys = ON")
        self._connection.execute("PRAGMA busy_timeout = 5000")
        self._connection.executescript(_SCHEMA)
        self._connection.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
        self._connection.commit()

    def __enter__(self) -> TaskStore:
        return self

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        self.close()

    def close(self) -> None:
        self._connection.close()

    # ---- 任务管理 -------------------------------------------------

    def create_task(
        self,
        record: TaskRecord,
        context: Mapping[str, Any],
        *,
        context_schema_version: int = SCHEMA_VERSION,
    ) -> TaskRecord:
        """写入任务与公共上下文；两者在同一个事务内完成。"""
        self._check_status(record.status)
        payload = _json(context)
        now = record.created_at
        try:
            with self._connection:
                self._connection.execute(
                    "insert into tasks (task_id, status, created_at, started_at, "
                    "finished_at, running_since, result_version, error_code, "
                    "error_detail, revision) values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        record.task_id,
                        record.status,
                        record.created_at,
                        record.started_at,
                        record.finished_at,
                        record.running_since,
                        record.result_version,
                        record.error_code,
                        record.error_detail,
                        record.revision,
                    ),
                )
                self._connection.execute(
                    "insert into task_context (task_id, schema_version, context_json, "
                    "context_sha256, revision, created_at, updated_at) "
                    "values (?, ?, ?, ?, 0, ?, ?)",
                    (
                        record.task_id,
                        context_schema_version,
                        payload,
                        _sha256(payload),
                        now,
                        now,
                    ),
                )
        except sqlite3.IntegrityError as exc:
            raise TaskStateError(f"任务已存在: {record.task_id}") from exc
        return self.get_task(record.task_id)

    def get_task(self, task_id: str) -> TaskRecord:
        """按 id 取任务；不存在抛 ``TaskNotFoundError``。"""
        row = self._connection.execute(
            "select * from tasks where task_id = ?", (task_id,)
        ).fetchone()
        if row is None:
            raise TaskNotFoundError(f"任务不存在: {task_id}")
        return _task(row)

    def list_tasks(self, *, status: str | None = None) -> tuple[TaskRecord, ...]:
        """按创建时间升序列出任务，可按状态过滤。"""
        if status is None:
            rows = self._connection.execute(
                "select * from tasks order by created_at, task_id"
            ).fetchall()
        else:
            self._check_status(status)
            rows = self._connection.execute(
                "select * from tasks where status = ? order by created_at, task_id",
                (status,),
            ).fetchall()
        return tuple(_task(row) for row in rows)

    def update_task(
        self,
        task_id: str,
        *,
        expected_revision: int | None = None,
        **fields: str | None,
    ) -> TaskRecord:
        """更新任务管理字段；``expected_revision`` 给定时走 CAS。"""
        unknown = set(fields) - _TASK_FIELDS
        if unknown:
            raise TaskStateError(f"不允许更新任务字段: {', '.join(sorted(unknown))}")
        if not fields:
            raise TaskStateError("没有可更新的任务字段")
        if "status" in fields:
            self._check_status(str(fields["status"]))
        assignments = ", ".join(f"{key} = ?" for key in fields)
        values = [fields[key] for key in fields]
        sql = f"update tasks set {assignments}, revision = revision + 1 where task_id = ?"
        if expected_revision is not None:
            sql += " and revision = ?"
            values.append(expected_revision)
        values.append(task_id)
        cursor = self._connection.execute(sql, values)
        self._connection.commit()
        if cursor.rowcount == 0:
            if expected_revision is not None:
                raise TaskStateError(f"任务修订号不匹配: {task_id}")
            raise TaskNotFoundError(f"任务不存在: {task_id}")
        return self.get_task(task_id)

    def enqueue_task(self, task_id: str, *, queued_at: str | None = None) -> bool:
        """原子地把 created 任务放入待执行队列；重复入队返回 False。"""
        del queued_at  # 队列时间不单独存；领取时才有 started_at。
        cursor = self._connection.execute(
            "update tasks set status = 'queued', revision = revision + 1 "
            "where task_id = ? and status = 'created'",
            (task_id,),
        )
        self._connection.commit()
        return cursor.rowcount == 1

    def claim_task(self, task_id: str, *, started_at: str) -> bool:
        """原子领取 queued 任务；并发 worker 只有一个能成功。"""
        cursor = self._connection.execute(
            "update tasks set status = 'ingesting', started_at = ?, "
            "running_since = ?, revision = revision + 1 "
            "where task_id = ? and status = 'queued'",
            (started_at, started_at, task_id),
        )
        self._connection.commit()
        return cursor.rowcount == 1

    def reset_failed_task(self, task_id: str, *, reset_at: str | None = None) -> bool:
        """把 failed 任务清回 created，并清空旧子任务，供原地重试。"""
        del reset_at
        cursor = self._connection.execute(
            "update tasks set status = 'created', started_at = null, finished_at = null, "
            "running_since = null, result_version = null, error_code = null, "
            "error_detail = null, revision = revision + 1 "
            "where task_id = ? and status = 'failed'",
            (task_id,),
        )
        if cursor.rowcount != 1:
            self._connection.commit()
            return False
        self._connection.execute("delete from subtasks where task_id = ?", (task_id,))
        self._connection.commit()
        return True

    def delete_task(self, task_id: str) -> bool:
        """删除任务；context、subtasks、states 由外键级联删除。"""
        cursor = self._connection.execute("delete from tasks where task_id = ?", (task_id,))
        self._connection.commit()
        return cursor.rowcount == 1

    # ---- 公共上下文 -----------------------------------------------

    def get_context(self, task_id: str) -> TaskContextRecord:
        """取任务公共上下文。"""
        row = self._connection.execute(
            "select task_id, schema_version, context_json, context_sha256, revision, "
            "created_at, updated_at, "
            "length(cast(context_json as blob)) as context_bytes "
            "from task_context where task_id = ?",
            (task_id,),
        ).fetchone()
        if row is None:
            raise TaskNotFoundError(f"任务上下文不存在: {task_id}")
        return _context(row)

    def update_context(
        self,
        task_id: str,
        context: Mapping[str, Any],
        *,
        expected_revision: int | None = None,
    ) -> TaskContextRecord:
        """更新公共上下文；只允许任务处于 ``created``。"""
        task = self.get_task(task_id)
        if task.status != "created":
            raise TaskStateError("任务开始后公共上下文不可修改")
        payload = _json(context)
        now = _now()
        sql = (
            "update task_context set schema_version = ?, context_json = ?, "
            "context_sha256 = ?, updated_at = ?, revision = revision + 1 "
            "where task_id = ?"
        )
        values: list[Any] = [SCHEMA_VERSION, payload, _sha256(payload), now, task_id]
        if expected_revision is not None:
            sql += " and revision = ?"
            values.append(expected_revision)
        cursor = self._connection.execute(sql, values)
        self._connection.commit()
        if cursor.rowcount == 0:
            raise TaskStateError(f"任务上下文修订号不匹配: {task_id}")
        return self.get_context(task_id)

    # ---- 阶段状态 -------------------------------------------------

    def begin_stage(
        self, task_id: str, stage: str, *, started_at: str | None = None
    ) -> StateRecord:
        """开始一个阶段；重复开始会保留已有 payload 并递增 revision。"""
        self._check_stage(stage)
        now = started_at or _now()
        with self._connection:
            row = self._connection.execute(
                "select payload_json, created_at, revision from task_state "
                "where task_id = ? and stage = ?",
                (task_id, stage),
            ).fetchone()
            if row is None:
                self._connection.execute(
                    "insert into task_state (task_id, stage, status, revision, "
                    "schema_version, payload_json, payload_sha256, created_at, updated_at) "
                    "values (?, ?, 'running', 1, ?, '{}', ?, ?, ?)",
                    (task_id, stage, SCHEMA_VERSION, _sha256("{}"), now, now),
                )
            else:
                self._connection.execute(
                    "update task_state set status = 'running', revision = revision + 1, "
                    "updated_at = ? where task_id = ? and stage = ?",
                    (now, task_id, stage),
                )
        return self.get_state(task_id, stage)

    def record_stage(
        self,
        task_id: str,
        stage: str,
        payload: Mapping[str, Any],
        *,
        expected_revision: int | None = None,
    ) -> StateRecord:
        """写入阶段成功结果；同一阶段只保留最新一份 payload。"""
        self._check_stage(stage)
        body = _json(payload)
        digest = _sha256(body)
        now = _now()
        with self._connection:
            row = self._connection.execute(
                "select revision, created_at from task_state where task_id = ? and stage = ?",
                (task_id, stage),
            ).fetchone()
            if row is None:
                self._connection.execute(
                    "insert into task_state (task_id, stage, status, revision, "
                    "schema_version, payload_json, payload_sha256, created_at, updated_at) "
                    "values (?, ?, 'succeeded', 1, ?, ?, ?, ?, ?)",
                    (task_id, stage, SCHEMA_VERSION, body, digest, now, now),
                )
            else:
                if expected_revision is not None and int(row["revision"]) != expected_revision:
                    raise TaskStateError(f"阶段修订号不匹配: {task_id}/{stage}")
                self._connection.execute(
                    "update task_state set status = 'succeeded', revision = revision + 1, "
                    "schema_version = ?, payload_json = ?, payload_sha256 = ?, updated_at = ? "
                    "where task_id = ? and stage = ?",
                    (SCHEMA_VERSION, body, digest, now, task_id, stage),
                )
        return self.get_state(task_id, stage)

    def fail_stage(self, task_id: str, stage: str, error: str) -> StateRecord:
        """写入阶段失败结果。"""
        return self.record_stage(task_id, stage, {"error": error})

    def get_state(self, task_id: str, stage: str) -> StateRecord:
        """取一个阶段的当前状态。"""
        self._check_stage(stage)
        row = self._connection.execute(
            "select task_id, stage, status, revision, schema_version, payload_json, "
            "payload_sha256, created_at, updated_at, "
            "length(cast(payload_json as blob)) as payload_bytes "
            "from task_state where task_id = ? and stage = ?",
            (task_id, stage),
        ).fetchone()
        if row is None:
            raise TaskNotFoundError(f"阶段状态不存在: {task_id}/{stage}")
        return _state(row)

    def list_states(self, task_id: str) -> tuple[StateRecord, ...]:
        """按阶段顺序列出任务的全部阶段状态。"""
        rows = self._connection.execute(
            "select task_id, stage, status, revision, schema_version, payload_json, "
            "payload_sha256, created_at, updated_at, "
            "length(cast(payload_json as blob)) as payload_bytes "
            "from task_state where task_id = ?",
            (task_id,),
        ).fetchall()
        states = sorted(
            (_state(row) for row in rows),
            key=lambda item: _STAGE_RANK[item.stage],
        )
        return tuple(states)

    def delete_states(self, task_id: str, *, from_stage: str | None = None) -> int:
        """删除阶段状态；给定 ``from_stage`` 时删除该阶段及其后。"""
        if from_stage is None:
            cursor = self._connection.execute(
                "delete from task_state where task_id = ?", (task_id,)
            )
        else:
            self._check_stage(from_stage)
            stages = _STAGE_ORDER[_STAGE_RANK[from_stage] :]
            placeholders = ",".join("?" for _ in stages)
            cursor = self._connection.execute(
                f"delete from task_state where task_id = ? and stage in ({placeholders})",
                (task_id, *stages),
            )
        self._connection.commit()
        return cursor.rowcount

    # ---- 子任务 ---------------------------------------------------

    def create_subtask(self, record: SubtaskRecord) -> SubtaskRecord:
        """写入成员子任务；同一任务同一成员只允许一行。"""
        self._check_subtask_status(record.status)
        updated_at = record.updated_at or _now()
        try:
            self._connection.execute(
                "insert into subtasks (task_id, member_key, member_type, member_sha256, "
                "status, attempts, last_error, updated_at) values (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    record.task_id,
                    record.member_key,
                    record.member_type,
                    record.member_sha256,
                    record.status,
                    record.attempts,
                    record.last_error,
                    updated_at,
                ),
            )
            self._connection.commit()
        except sqlite3.IntegrityError as exc:
            raise TaskStateError(f"子任务已存在: {record.task_id}/{record.member_key}") from exc
        return self.get_subtask(record.task_id, record.member_key)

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
            f"update subtasks set {assignments}, updated_at = ? "
            "where task_id = ? and member_key = ?",
            (*values, _now(), task_id, member_key),
        )
        self._connection.commit()
        if cursor.rowcount == 0:
            raise TaskNotFoundError(f"子任务不存在: {task_id}/{member_key}")
        return self.get_subtask(task_id, member_key)

    # ---- 互查 -----------------------------------------------------

    def get_task_bundle(self, task_id: str) -> TaskBundle:
        """返回 task、context、subtasks、states 的聚合视图。"""
        return TaskBundle(
            task=self.get_task(task_id),
            context=self.get_context(task_id),
            subtasks=self.list_subtasks(task_id),
            states=self.list_states(task_id),
        )

    def get_task_view_bundle(self, task_id: str) -> TaskBundle:
        """在同一读快照内返回 task/context/subtasks/states，供详情视图使用。"""
        self._connection.execute("BEGIN")
        try:
            bundle = self.get_task_bundle(task_id)
        finally:
            self._connection.commit()
        return bundle

    def list_task_summaries(
        self,
        *,
        limit: int = 50,
        cursor: tuple[str, str] | None = None,
        status: str | None = None,
    ) -> list[dict[str, Any]]:
        """一条聚合查询返回任务列表摘要；不反序列化阶段 payload。"""
        if limit < 1:
            raise TaskStateError("limit 必须大于 0")
        clauses: list[str] = []
        values: list[Any] = []
        if status is not None:
            self._check_status(status)
            clauses.append("t.status = ?")
            values.append(status)
        if cursor is not None:
            clauses.append("(t.created_at < ? or (t.created_at = ? and t.task_id < ?))")
            values.extend((cursor[0], cursor[0], cursor[1]))
        where = f"where {' and '.join(clauses)}" if clauses else ""
        values.append(limit)
        rows = self._connection.execute(
            "select t.task_id, t.status, t.created_at, t.started_at, t.finished_at, "
            "t.result_version, t.error_code, "
            "json_extract(c.context_json, '$.ability.full_name') as ability_full_name, "
            "json_extract(c.context_json, '$.ability.version') as ability_version, "
            "(select count(*) from subtasks s where s.task_id = t.task_id) as subtask_count, "
            "(select count(*) from task_state st where st.task_id = t.task_id) as stage_count, "
            "(select json_extract(st.payload_json, '$.decision') from task_state st "
            " where st.task_id = t.task_id and st.stage = 'evaluation') as decision, "
            "coalesce(length(cast(c.context_json as blob)), 0) + "
            "coalesce((select sum(length(cast(st.payload_json as blob))) from task_state st "
            " where st.task_id = t.task_id), 0) as payload_bytes "
            "from tasks t left join task_context c on c.task_id = t.task_id "
            f"{where} order by t.created_at desc, t.task_id desc limit ?",
            values,
        ).fetchall()
        return [_summary(row) for row in rows]

    def get_subtask_view(self, task_id: str, member_key: str) -> SubtaskView:
        """返回子任务及其父任务。"""
        return SubtaskView(
            task=self.get_task(task_id),
            subtask=self.get_subtask(task_id, member_key),
        )

    def get_state_view(self, task_id: str, stage: str) -> StateView:
        """返回阶段状态及其父任务。"""
        return StateView(task=self.get_task(task_id), state=self.get_state(task_id, stage))

    def list_tasks_by_member(self, member_key: str) -> tuple[TaskRecord, ...]:
        """按成员键反查相关任务。"""
        rows = self._connection.execute(
            "select distinct t.* from tasks t join subtasks s on s.task_id = t.task_id "
            "where s.member_key = ? order by t.created_at desc, t.task_id",
            (member_key,),
        ).fetchall()
        return tuple(_task(row) for row in rows)

    def list_tasks_by_stage(
        self, stage: str, *, status: str | None = None
    ) -> tuple[TaskRecord, ...]:
        """按阶段（可选阶段状态）反查任务。"""
        self._check_stage(stage)
        if status is None:
            rows = self._connection.execute(
                "select distinct t.* from tasks t join task_state st on st.task_id = t.task_id "
                "where st.stage = ? order by t.created_at desc, t.task_id",
                (stage,),
            ).fetchall()
        else:
            self._check_state_status(status)
            rows = self._connection.execute(
                "select distinct t.* from tasks t join task_state st on st.task_id = t.task_id "
                "where st.stage = ? and st.status = ? "
                "order by t.created_at desc, t.task_id",
                (stage, status),
            ).fetchall()
        return tuple(_task(row) for row in rows)

    # ---- 校验 -----------------------------------------------------

    _check_status = staticmethod(check_task_status)
    _check_subtask_status = staticmethod(check_subtask_status)
    _check_stage = staticmethod(check_stage)
    _check_state_status = staticmethod(check_state_status)
