# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""Evolution 契约对象：输入 DTO、输出 VO 与 VO 组装函数。"""

from ghrah_evolution.entity.inputs import (
    AbilitySelection,
    CatalogTrajectoriesInput,
    ConfigGetInput,
    TaskAdoptInput,
    TaskCancelInput,
    TaskGetInput,
    TaskRetryInput,
    TaskRollbackInput,
    TasksCreateInput,
    TasksListInput,
    TaskStartInput,
    TaskViewGetInput,
    TrajectorySelection,
)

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
