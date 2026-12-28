# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""任务门面：每个动作一行显式路由，只做调用与结果归一。"""

from __future__ import annotations

from ghrah_evolution.entity.inputs import (
    TaskAdoptInput,
    TaskCancelInput,
    TaskGetInput,
    TaskRetryInput,
    TaskRollbackInput,
    TasksCreateInput,
    TasksListInput,
    TaskStartInput,
    TaskViewGetInput,
)
from ghrah_evolution.entity.results import TaskDetailListVO
from ghrah_evolution.routing.actions import Action
from ghrah_evolution.routing.outcome import EFFECT_OCCURRED, NO_EFFECT, ActionOutcome, CallContext
from ghrah_evolution.routing.routes import RouteSpec
from ghrah_evolution.service.task_lifecycle import TaskLifecycleService
from ghrah_evolution.service.task_query_service import TaskQueryService

__all__ = ["TaskFacade"]


class TaskFacade:
    """任务查询与生命周期动作的薄门面。"""

    def __init__(self, queries: TaskQueryService, lifecycle: TaskLifecycleService) -> None:
        self._queries = queries
        self._lifecycle = lifecycle

    def routes(self) -> tuple[RouteSpec, ...]:
        """显式列出任务相关每个动作的路由行。"""
        return (
            RouteSpec(Action.TASKS_LIST, TasksListInput, self.tasks_list),
            RouteSpec(Action.TASKS_CREATE, TasksCreateInput, self.tasks_create),
            RouteSpec(Action.TASK_GET, TaskGetInput, self.task_get),
            RouteSpec(Action.TASK_VIEW_GET, TaskViewGetInput, self.task_view_get),
            RouteSpec(Action.TASK_START, TaskStartInput, self.task_start),
            RouteSpec(Action.TASK_RETRY, TaskRetryInput, self.task_retry),
            RouteSpec(Action.TASK_ADOPT, TaskAdoptInput, self.task_adopt),
            RouteSpec(Action.TASK_ROLLBACK, TaskRollbackInput, self.task_rollback),
            RouteSpec(Action.TASK_CANCEL, TaskCancelInput, self.task_cancel),
        )

    async def tasks_list(self, context: CallContext, arguments: TasksListInput) -> ActionOutcome:
        """任务列表：``view=full`` 返回完整详情数组，否则返回摘要页。"""
        del context
        if arguments.view == "full":
            return ActionOutcome(TaskDetailListVO(items=self._queries.list_tasks()), NO_EFFECT)
        page = self._queries.list_task_summaries(
            limit=arguments.limit, cursor=arguments.cursor, status=arguments.status
        )
        return ActionOutcome(page, NO_EFFECT)

    async def tasks_create(
        self, context: CallContext, arguments: TasksCreateInput
    ) -> ActionOutcome:
        """创建任务（目录选择或显式路径）。"""
        del context
        return ActionOutcome(await self._lifecycle.create(arguments), EFFECT_OCCURRED)

    async def task_get(self, context: CallContext, arguments: TaskGetInput) -> ActionOutcome:
        """读取任务详情。"""
        del context
        return ActionOutcome(self._queries.get(arguments.task_id), NO_EFFECT)

    async def task_view_get(
        self, context: CallContext, arguments: TaskViewGetInput
    ) -> ActionOutcome:
        """读取任务详情页全量视图。"""
        del context
        return ActionOutcome(self._queries.get_view(arguments.task_id), NO_EFFECT)

    async def task_start(self, context: CallContext, arguments: TaskStartInput) -> ActionOutcome:
        """启动任务。"""
        del context
        return ActionOutcome(await self._lifecycle.start(arguments.task_id), EFFECT_OCCURRED)

    async def task_retry(self, context: CallContext, arguments: TaskRetryInput) -> ActionOutcome:
        """重试失败任务。"""
        del context
        return ActionOutcome(await self._lifecycle.retry(arguments.task_id), EFFECT_OCCURRED)

    async def task_adopt(self, context: CallContext, arguments: TaskAdoptInput) -> ActionOutcome:
        """读取采纳事实。"""
        del context
        return ActionOutcome(await self._lifecycle.adopt(arguments.task_id), EFFECT_OCCURRED)

    async def task_rollback(
        self, context: CallContext, arguments: TaskRollbackInput
    ) -> ActionOutcome:
        """回退已采纳版本。"""
        del context
        return ActionOutcome(await self._lifecycle.rollback(arguments.task_id), EFFECT_OCCURRED)

    async def task_cancel(self, context: CallContext, arguments: TaskCancelInput) -> ActionOutcome:
        """取消正在执行的任务。"""
        del context
        return ActionOutcome(await self._lifecycle.cancel(arguments.task_id), EFFECT_OCCURRED)
