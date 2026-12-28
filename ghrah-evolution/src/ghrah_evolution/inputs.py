# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""Evolution 动作的输入 DTO；字段名与 ``ghrah.evolution/v1`` 的调用方约定一致。"""

from __future__ import annotations

from dataclasses import dataclass

from ghrah_evolution.service_ability import AbilitySelection

__all__ = [
    "AbilitySelection",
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
    """轨迹目录查询；轨迹经内核调用读取数据属主。"""

    limit: int = 200
    offset: int = 0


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
    """创建任务；目录选择与显式路径二选一。

    目录选择必须携带完整 ``ability`` 描述（身份、版本、绝对包根、包摘要与
    文件清单）；显式路径沿用 ``source_db`` + ``ability_root``。
    """

    source_db: str | None = None
    ability_root: str | None = None
    session_ids: tuple[str, ...] = ()
    selections: tuple[TrajectorySelection, ...] = ()
    ability: AbilitySelection | None = None
    model_endpoint: str | None = None
    task_id: str | None = None
    mode: str | None = None


@dataclass(frozen=True, slots=True)
class TaskIdInput:
    """按任务标识寻址的动作。"""

    task_id: str
