# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""任务仓储端口：服务层只经此接口读写 Evolution 自己的任务事实。"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from ghrah_evolution.core.domain.models import (
    AbilityBase,
    StateRecord,
    TaskBundle,
    TaskRecord,
)
from ghrah_evolution.entity.views import TaskSummaryRow

__all__ = [
    "ExecutionRequest",
    "SelectedTrajectory",
    "StoredRequest",
    "TaskRepository",
]


@dataclass(frozen=True, slots=True)
class SelectedTrajectory:
    """已解析的一条轨迹选择：指向可读的会话快照库。"""

    project_id: str
    session_id: str
    source_db: Path


@dataclass(frozen=True, slots=True)
class ExecutionRequest:
    """任务创建时冻结的执行参数（写入 task_context.request）。"""

    source_db: str
    sources: tuple[str, ...]
    ability_root: str
    model_endpoint: str
    session_ids: tuple[str, ...]
    selections: tuple[SelectedTrajectory, ...]
    mode: str


@dataclass(frozen=True, slots=True)
class StoredRequest:
    """执行器读取任务时需要的两项请求参数。"""

    model_endpoint: str
    mode: str


class TaskRepository(Protocol):
    """任务事实仓储端口。"""

    def exists(self) -> bool:
        """底层任务库是否已存在。"""

    def list_tasks(self, *, status: str | None = None) -> tuple[TaskRecord, ...]:
        """按状态过滤列出任务记录。"""

    def list_task_summaries(
        self, *, limit: int, cursor: tuple[str, str] | None, status: str | None
    ) -> tuple[TaskSummaryRow, ...]:
        """按分页条件返回摘要行。"""

    def get_task(self, task_id: str) -> TaskRecord:
        """读取任务行；不存在时抛 TaskNotFoundError。"""

    def get_task_bundle(self, task_id: str) -> TaskBundle:
        """读取任务详情聚合。"""

    def get_task_view_bundle(self, task_id: str) -> TaskBundle:
        """读取任务视图聚合。"""

    def get_state(self, task_id: str, stage: str) -> StateRecord:
        """读取某个阶段状态；不存在时抛 TaskStateError。"""

    def get_stored_request(self, task_id: str) -> StoredRequest:
        """读取任务上下文里保存的执行请求参数。"""

    def create_task(
        self,
        *,
        task_id: str,
        ability: AbilityBase,
        source: Path,
        check_report: Mapping[str, Any],
        created_at: str,
        session_ids: tuple[str, ...] | None,
        selections: tuple[SelectedTrajectory, ...] | None,
    ) -> TaskRecord:
        """创建任务并冻结公共输入。"""

    def save_request(self, task_id: str, request: ExecutionRequest) -> None:
        """把执行请求写入任务公共上下文。"""

    def enqueue_task(self, task_id: str) -> bool:
        """把 created 任务原子地置为 queued。"""

    def claim_task(self, task_id: str, *, started_at: str) -> bool:
        """把 queued 任务原子地置为 ingesting。"""

    def reset_failed_task(self, task_id: str) -> bool:
        """把 failed 任务原地重置为 created。"""

    def delete_states(self, task_id: str) -> int:
        """删除任务的全部阶段状态。"""

    def update_task(self, task_id: str, **changes: Any) -> TaskRecord:
        """按字段更新任务行。"""
