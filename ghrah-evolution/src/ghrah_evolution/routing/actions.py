# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""Evolution 对外动作的全局唯一身份清单（顺序与 ``evolution.toml`` 一致）。"""

from enum import StrEnum

__all__ = ["Action"]


class Action(StrEnum):
    """所有可经路由调用的 Evolution 动作，名称与 ``ghrah.evolution/v1`` 声明一字不差。"""

    CONFIG_GET = "config_get"
    CATALOG_TRAJECTORIES = "catalog_trajectories"
    TASKS_LIST = "tasks_list"
    TASKS_CREATE = "tasks_create"
    TASK_GET = "task_get"
    TASK_VIEW_GET = "task_view_get"
    TASK_START = "task_start"
    TASK_RETRY = "task_retry"
    TASK_ADOPT = "task_adopt"
    TASK_ROLLBACK = "task_rollback"
    TASK_CANCEL = "task_cancel"
