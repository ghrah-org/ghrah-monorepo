# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""任务查询用例：列表、摘要分页、详情与全量视图。"""

from __future__ import annotations

from typing import Protocol

from ghrah_evolution.core.domain.errors import TaskNotFoundError
from ghrah_evolution.entity.results import TaskDetailVO, TaskSummaryPageVO, TaskViewGetVO
from ghrah_evolution.entity.views import (
    build_summary_page,
    build_task_detail,
    build_task_view,
)
from ghrah_evolution.ports.task_repository import TaskRepository
from ghrah_evolution.service.config import (
    EvolutionConfig,
    decode_cursor,
    duration_ms,
    encode_cursor,
)

__all__ = ["ExecutionState", "TaskQueryService"]


class ExecutionState(Protocol):
    """查询用例需要的执行态探针。"""

    def is_running(self, task_id: str) -> bool:
        """任务当前是否有正在执行的作业。"""


class TaskQueryService:
    """只读任务查询；状态来自仓储，运行标记来自注入的执行态探针。"""

    def __init__(
        self,
        repository: TaskRepository,
        config: EvolutionConfig,
        executor: ExecutionState,
    ) -> None:
        self._repository = repository
        self._config = config
        self._executor = executor

    def list_tasks(self) -> tuple[TaskDetailVO, ...]:
        """返回全部任务详情，按创建时间倒序（与既有行为一致）。"""
        if not self._repository.exists():
            return ()
        items: list[TaskDetailVO] = []
        for task in self._repository.list_tasks():
            try:
                items.append(self.get(task.task_id))
            except TaskNotFoundError, ValueError, OSError:
                continue
        items.sort(key=lambda item: str(item.created_at), reverse=True)
        return tuple(items)

    def get(self, task_id: str) -> TaskDetailVO:
        """读取任务详情 VO。"""
        bundle = self._repository.get_task_bundle(task_id)
        return build_task_detail(
            bundle,
            mode_default=self._config.mode,
            job_running=self._executor.is_running(task_id),
            duration_ms=duration_ms,
        )

    def get_view(self, task_id: str) -> TaskViewGetVO:
        """读取任务详情页的全量视图 VO（含 etag）。"""
        bundle = self._repository.get_task_view_bundle(task_id)
        return build_task_view(
            bundle,
            mode_default=self._config.mode,
            job_running=self._executor.is_running(task_id),
            duration_ms=duration_ms,
        )

    def list_task_summaries(
        self,
        *,
        limit: int = 50,
        cursor: str | None = None,
        status: str | None = None,
    ) -> TaskSummaryPageVO:
        """摘要分页；不加载阶段 payload。"""
        if not self._repository.exists():
            return TaskSummaryPageVO(items=(), next_cursor=None)
        decoded = decode_cursor(cursor) if cursor else None
        clamped = max(1, min(limit, 200))
        rows = self._repository.list_task_summaries(
            limit=clamped + 1,
            cursor=decoded,
            status=status,
        )
        return build_summary_page(
            rows,
            limit=clamped,
            encode_cursor=encode_cursor,
            duration_ms=duration_ms,
        )
