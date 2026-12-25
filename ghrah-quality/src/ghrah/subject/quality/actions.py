# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""Quality 对外动作的全局唯一身份清单。"""

from enum import StrEnum

__all__ = ["Action"]


class Action(StrEnum):
    """所有可经路由调用的 Quality 动作，名称与 ``ghrah.quality/v1`` 声明一字不差。"""

    CONFIG_GET = "config_get"
    TASK_CANCEL = "task_cancel"
    TASK_GET = "task_get"
    TASK_REPORT = "task_report"
    TASK_START = "task_start"
    TASKS_CREATE = "tasks_create"
    TASKS_LIST = "tasks_list"
