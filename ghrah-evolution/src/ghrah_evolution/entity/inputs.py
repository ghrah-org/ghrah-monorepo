# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""Evolution 动作的输入 DTO；每个动作拥有专属类型，字段名与线上约定一致。"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

__all__ = [
    "AbilitySelection",
    "CatalogTrajectoriesInput",
    "ConfigGetInput",
    "TaskAdoptInput",
    "TaskCancelInput",
    "TaskGetInput",
    "TaskRetryInput",
    "TaskRollbackInput",
    "TaskStartInput",
    "TaskViewGetInput",
    "TasksCreateInput",
    "TasksListInput",
    "TrajectorySelection",
]


@dataclass(frozen=True, slots=True)
class ConfigGetInput:
    """配置查询没有参数；空对象是唯一合法输入。"""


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
class AbilitySelection:
    """创建任务时携带的已选 ability 版本描述（来自 Core 能力目录）。"""

    full_name: str
    version: str
    package_root: str
    package_digest: str
    files: Mapping[str, str]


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
class TaskGetInput:
    """读取单个任务详情。"""

    task_id: str


@dataclass(frozen=True, slots=True)
class TaskViewGetInput:
    """读取任务详情页全量视图。"""

    task_id: str


@dataclass(frozen=True, slots=True)
class TaskStartInput:
    """启动或排队一个任务。"""

    task_id: str


@dataclass(frozen=True, slots=True)
class TaskRetryInput:
    """原地重置失败任务并重新排队。"""

    task_id: str


@dataclass(frozen=True, slots=True)
class TaskAdoptInput:
    """读取任务评测阶段记录的采纳事实。"""

    task_id: str


@dataclass(frozen=True, slots=True)
class TaskRollbackInput:
    """回退已采纳版本。"""

    task_id: str


@dataclass(frozen=True, slots=True)
class TaskCancelInput:
    """请求取消正在执行的任务。"""

    task_id: str
