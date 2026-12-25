# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""Evolution 对外动作的全局唯一身份清单。"""

from enum import StrEnum

__all__ = ["Action"]


class Action(StrEnum):
    """所有可经路由调用的 Evolution 动作，名称与 ``ghrah.evolution/v1`` 声明一字不差。"""

    CATALOG_ABILITIES = "catalog_abilities"
    CATALOG_TRAJECTORIES = "catalog_trajectories"
    CONFIG_GET = "config_get"
    MODELS_LIST = "models_list"
    TASK_ADOPT = "task_adopt"
    TASK_CANCEL = "task_cancel"
    TASK_GET = "task_get"
    TASK_RETRY = "task_retry"
    TASK_ROLLBACK = "task_rollback"
    TASK_START = "task_start"
    TASK_VIEW_GET = "task_view_get"
    TASKS_CREATE = "tasks_create"
    TASKS_LIST = "tasks_list"
