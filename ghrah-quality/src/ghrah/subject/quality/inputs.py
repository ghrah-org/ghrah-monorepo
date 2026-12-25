# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""Quality 动作的输入 DTO；字段与 ``ghrah.quality/v1`` 的调用方约定一致。"""

from __future__ import annotations

from dataclasses import dataclass

__all__ = ["EmptyInput", "TaskIdInput", "TasksCreateInput", "TasksListInput"]


@dataclass(frozen=True, slots=True)
class EmptyInput:
    """无参数动作的输入占位。"""


@dataclass(frozen=True, slots=True)
class TasksListInput:
    """任务列表；``root`` 为空时使用服务配置的任务库根。"""

    limit: int = 50
    cursor: str | None = None
    root: str | None = None
    project_id: str | None = None


@dataclass(frozen=True, slots=True)
class TasksCreateInput:
    """创建检查任务；``package`` 与 ``ability`` 二选一。"""

    package: str | None = None
    ability: str | None = None
    ability_version: str | None = None
    skill: str | None = None
    project_id: str | None = None
    model_endpoint: str | None = None
    max_turns: int | None = None
    max_tool_calls: int | None = None
    timeout_s: int | None = None
    auto_start: bool = False


@dataclass(frozen=True, slots=True)
class TaskIdInput:
    """按检查标识寻址的动作。"""

    check_id: str
