# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""任务状态库的行映射。

把 ``sqlite3.Row`` 转成领域记录和任务摘要字典；计算列由查询语句给出别名，
这里只做字段读取与类型收窄，不访问连接、不提交事务。
"""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from ghrah_evolution.core.domain.models import (
    StateRecord,
    SubtaskRecord,
    TaskContextRecord,
    TaskRecord,
)

__all__ = [
    "context_from_row",
    "state_from_row",
    "subtask_from_row",
    "summary_from_row",
    "task_from_row",
]


def task_from_row(row: sqlite3.Row) -> TaskRecord:
    """把 tasks 表的一行映射为任务记录。"""
    return TaskRecord(
        task_id=str(row["task_id"]),
        status=str(row["status"]),
        created_at=str(row["created_at"]),
        started_at=row["started_at"],
        finished_at=row["finished_at"],
        running_since=row["running_since"],
        result_version=row["result_version"],
        error_code=row["error_code"],
        error_detail=row["error_detail"],
        revision=int(row["revision"]),
    )


def context_from_row(row: sqlite3.Row) -> TaskContextRecord:
    """把带 ``context_bytes`` 计算列的上下文行映射为任务上下文记录。"""
    return TaskContextRecord(
        task_id=str(row["task_id"]),
        schema_version=int(row["schema_version"]),
        context=json.loads(str(row["context_json"])),
        context_sha256=str(row["context_sha256"]),
        revision=int(row["revision"]),
        created_at=str(row["created_at"]),
        updated_at=str(row["updated_at"]),
        context_bytes=int(row["context_bytes"]),
    )


def state_from_row(row: sqlite3.Row) -> StateRecord:
    """把带 ``payload_bytes`` 计算列的阶段状态行映射为状态记录。"""
    return StateRecord(
        task_id=str(row["task_id"]),
        stage=str(row["stage"]),
        status=str(row["status"]),
        revision=int(row["revision"]),
        schema_version=int(row["schema_version"]),
        payload=json.loads(str(row["payload_json"])),
        payload_sha256=str(row["payload_sha256"]),
        created_at=str(row["created_at"]),
        updated_at=str(row["updated_at"]),
        payload_bytes=int(row["payload_bytes"]),
    )


def subtask_from_row(row: sqlite3.Row) -> SubtaskRecord:
    """把 subtasks 表的一行映射为成员子任务记录。"""
    return SubtaskRecord(
        task_id=str(row["task_id"]),
        member_key=str(row["member_key"]),
        member_type=str(row["member_type"]),
        member_sha256=str(row["member_sha256"]),
        status=str(row["status"]),
        attempts=int(row["attempts"]),
        last_error=row["last_error"],
        updated_at=str(row["updated_at"]),
    )


def summary_from_row(row: sqlite3.Row) -> dict[str, Any]:
    """把任务摘要聚合查询的一行映射为对外字典。"""
    return {
        "task_id": str(row["task_id"]),
        "status": str(row["status"]),
        "created_at": str(row["created_at"]),
        "started_at": row["started_at"],
        "finished_at": row["finished_at"],
        "result_version": row["result_version"],
        "error_code": row["error_code"],
        "ability_full_name": row["ability_full_name"],
        "ability_version": row["ability_version"],
        "subtask_count": int(row["subtask_count"]),
        "stage_count": int(row["stage_count"]),
        "decision": row["decision"],
        "payload_bytes": int(row["payload_bytes"]),
    }
