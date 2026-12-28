# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""动作 → 唯一公开输出 VO 的显式注册表。"""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType
from typing import Any

from ghrah_evolution.entity.results import (
    CatalogTrajectoriesVO,
    ConfigVO,
    TaskAdoptVO,
    TaskCancelVO,
    TaskDetailListVO,
    TaskDetailVO,
    TaskJobVO,
    TaskRollbackVO,
    TaskSummaryPageVO,
    TaskViewGetVO,
)
from ghrah_evolution.routing.actions import Action
from ghrah_evolution.routing.errors import EvolutionContractError
from ghrah_evolution.routing.outcome import ActionOutcome

__all__ = ["VO_TYPES", "validate_outcome"]

VO_TYPES: Mapping[Action, Any] = MappingProxyType(
    {
        Action.CONFIG_GET: ConfigVO,
        Action.CATALOG_TRAJECTORIES: CatalogTrajectoriesVO,
        Action.TASKS_LIST: TaskSummaryPageVO | TaskDetailListVO,
        Action.TASKS_CREATE: TaskDetailVO,
        Action.TASK_GET: TaskDetailVO,
        Action.TASK_VIEW_GET: TaskViewGetVO,
        Action.TASK_START: TaskJobVO,
        Action.TASK_RETRY: TaskJobVO,
        Action.TASK_ADOPT: TaskAdoptVO,
        Action.TASK_ROLLBACK: TaskRollbackVO,
        Action.TASK_CANCEL: TaskCancelVO,
    }
)


def validate_outcome(action: Action, outcome: Any) -> ActionOutcome:
    """校验门面返回的 ActionOutcome：类型、effect 与 VO 归属。"""
    if not isinstance(outcome, ActionOutcome):
        raise EvolutionContractError(f"动作 {action.value} 的处理函数必须返回 ActionOutcome")
    vo_type = VO_TYPES.get(action)
    if vo_type is None:
        raise EvolutionContractError(f"动作 {action.value} 未登记 VO 类型")
    if not isinstance(outcome.value, vo_type):
        raise EvolutionContractError(f"动作 {action.value} 返回了未登记的 VO 类型")
    return outcome
