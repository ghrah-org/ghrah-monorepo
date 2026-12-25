# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""Evolution 动作的输入 DTO；字段名与 ``ghrah.evolution/v1`` 的调用方约定一致。"""

from __future__ import annotations

from dataclasses import dataclass

__all__ = [
    "CatalogTrajectoriesInput",
    "EmptyInput",
    "TaskIdInput",
    "TasksCreateInput",
    "TasksListInput",
    "TrajectorySelection",
]


@dataclass(frozen=True, slots=True)
class EmptyInput:
    """无参数动作的输入占位。"""


@dataclass(frozen=True, slots=True)
class CatalogTrajectoriesInput:
    """轨迹目录查询；``interface_url`` 为空时回落到服务配置。"""

    limit: int = 200
    offset: int = 0
    interface_url: str | None = None


@dataclass(frozen=True, slots=True)
class TasksListInput:
    """任务列表；``view="full"`` 返回完整记录，否则返回摘要。"""

    limit: int = 50
    cursor: str | None = None
    status: str | None = None
    view: str = "summary"


@dataclass(frozen=True, slots=True)
class TrajectorySelection:
    """跨 project 的轨迹选择；``project_id`` 只用于消歧。"""

    project_id: str
    session_id: str


@dataclass(frozen=True, slots=True)
class TasksCreateInput:
    """创建任务；目录选择与显式路径二选一。"""

    source_db: str | None = None
    ability_root: str | None = None
    session_ids: tuple[str, ...] = ()
    selections: tuple[TrajectorySelection, ...] = ()
    ability_full_name: str | None = None
    model_endpoint: str | None = None
    task_id: str | None = None
    mode: str | None = None
    interface_url: str | None = None


@dataclass(frozen=True, slots=True)
class TaskIdInput:
    """按任务标识寻址的动作。"""

    task_id: str
