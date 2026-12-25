# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""动作处理函数；业务仍在 :class:`QualityCheckService`，这里只做参数整形。"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ghrah.subject.quality.actions import Action
from ghrah.subject.quality.config import QualityHttpConfig
from ghrah.subject.quality.inputs import (
    EmptyInput,
    TaskIdInput,
    TasksCreateInput,
    TasksListInput,
)
from ghrah.subject.quality.locate import locate_ability_package
from ghrah.subject.quality.models import Budget
from ghrah.subject.quality.payloads import (
    handle_payload,
    report_payload,
    status_payload,
    summary_payload,
)
from ghrah.subject.quality.routing import RouteSpec
from ghrah.subject.quality.service import QualityCheckService

__all__ = ["HANDLERS", "QualityRuntime"]


@dataclass(frozen=True, slots=True)
class QualityRuntime:
    """一次运行需要的配置与服务句柄。"""

    config: QualityHttpConfig
    service: QualityCheckService

    def root_of(self, root: str | None) -> str:
        """查询根：参数里给了就用参数的，否则用配置默认值。"""

        return root or str(self.config.root)


def _config(runtime: QualityRuntime, _payload: EmptyInput) -> dict[str, Any]:
    return {"root": str(runtime.config.root), "max_attempts": runtime.config.max_attempts}


def _tasks_list(runtime: QualityRuntime, payload: TasksListInput) -> Any:
    async def run() -> dict[str, Any]:
        page = await runtime.service.list(
            root=runtime.root_of(payload.root),
            limit=payload.limit,
            cursor=payload.cursor,
            project_id=payload.project_id,
        )
        return {
            "items": [summary_payload(item) for item in page.items],
            "next_cursor": page.next_cursor,
            "has_more": page.has_more,
        }

    return run()


def _budget(payload: TasksCreateInput) -> Budget | None:
    if payload.max_turns is None and payload.max_tool_calls is None and payload.timeout_s is None:
        return None
    overrides: dict[str, int] = {}
    if payload.max_turns is not None:
        overrides["max_turns"] = payload.max_turns
    if payload.max_tool_calls is not None:
        overrides["max_tool_calls"] = payload.max_tool_calls
    if payload.timeout_s is not None:
        overrides["timeout_s"] = payload.timeout_s
    return Budget(**overrides)


def _resolve_package(payload: TasksCreateInput, ability_roots: tuple[Path, ...]) -> str:
    if payload.package is not None and payload.ability is not None:
        raise ValueError("package 与 ability 只能二选一")
    if payload.package is not None:
        return payload.package
    if payload.ability is None:
        raise ValueError("必须提供 package 或 ability 之一")
    located = locate_ability_package(
        payload.ability, payload.ability_version, ability_roots=ability_roots
    )
    return str(located)


def _tasks_create(runtime: QualityRuntime, payload: TasksCreateInput) -> Any:
    package = _resolve_package(payload, ())

    async def run() -> dict[str, Any]:
        handle = await runtime.service.create(
            root=runtime.config.root,
            package=package,
            skill=payload.skill,
            project_id=payload.project_id,
            model_endpoint=payload.model_endpoint,
            budget=_budget(payload),
            auto_start=payload.auto_start,
        )
        return handle_payload(handle)

    return run()


def _task_get(runtime: QualityRuntime, payload: TaskIdInput) -> Any:
    async def run() -> dict[str, Any]:
        current = await runtime.service.status(root=runtime.config.root, check_id=payload.check_id)
        return status_payload(current)

    return run()


def _task_start(runtime: QualityRuntime, payload: TaskIdInput) -> Any:
    async def run() -> dict[str, Any]:
        current = await runtime.service.start(root=runtime.config.root, check_id=payload.check_id)
        return status_payload(current)

    return run()


def _task_cancel(runtime: QualityRuntime, payload: TaskIdInput) -> Any:
    async def run() -> dict[str, Any]:
        current = await runtime.service.cancel(root=runtime.config.root, check_id=payload.check_id)
        return status_payload(current)

    return run()


def _task_report(runtime: QualityRuntime, payload: TaskIdInput) -> Any:
    async def run() -> dict[str, Any]:
        report = await runtime.service.result(root=runtime.config.root, check_id=payload.check_id)
        return report_payload(report)

    return run()


HANDLERS: tuple[RouteSpec, ...] = (
    RouteSpec(Action.CONFIG_GET, EmptyInput, _config, "NO_EFFECT"),
    RouteSpec(Action.TASKS_LIST, TasksListInput, _tasks_list, "NO_EFFECT"),
    RouteSpec(Action.TASKS_CREATE, TasksCreateInput, _tasks_create, "EFFECT_OCCURRED"),
    RouteSpec(Action.TASK_GET, TaskIdInput, _task_get, "NO_EFFECT"),
    RouteSpec(Action.TASK_START, TaskIdInput, _task_start, "EFFECT_OCCURRED"),
    RouteSpec(Action.TASK_CANCEL, TaskIdInput, _task_cancel, "EFFECT_OCCURRED"),
    RouteSpec(Action.TASK_REPORT, TaskIdInput, _task_report, "NO_EFFECT"),
)
