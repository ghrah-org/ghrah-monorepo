# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""运行时 Scheme 声明与启动期契约校验。"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import is_dataclass
from types import UnionType
from typing import Any, get_args

from ghrah_evolution.routing.actions import Action
from ghrah_evolution.routing.errors import EvolutionContractError
from ghrah_evolution.routing.routes import RouteSpec

__all__ = ["SCHEMES", "validate_contract"]

SCHEMES: tuple[dict[str, Any], ...] = (
    {
        "name": "evolution",
        "contract": "ghrah.evolution/v1",
        "actions": [action.value for action in Action],
    },
    {
        "name": "lifecycle",
        "contract": "ghrah.service-lifecycle/v1",
        "actions": ["publish_ui"],
    },
)


def _vo_is_valid(vo_type: Any) -> bool:
    if isinstance(vo_type, UnionType):
        members = get_args(vo_type)
        return bool(members) and all(_vo_is_valid(member) for member in members)
    return isinstance(vo_type, type) and is_dataclass(vo_type)


def validate_contract(
    routes: Mapping[Action, RouteSpec],
    *,
    schemes: tuple[dict[str, Any], ...] = SCHEMES,
    vo_types: Mapping[Action, Any] | None = None,
) -> None:
    """装配期校验：Action、SCHEMES、路由表与 VO 注册表必须互相完整一致。"""
    from ghrah_evolution.routing.vo_contract import VO_TYPES

    resolved_vo = VO_TYPES if vo_types is None else vo_types
    errors: list[str] = []
    declared = [action.value for action in Action]
    names = [str(item.get("name")) for item in schemes]
    if "evolution" not in names:
        errors.append("SCHEMES 缺少 evolution 声明")
    else:
        evolution = next(item for item in schemes if item.get("name") == "evolution")
        if evolution.get("contract") != "ghrah.evolution/v1":
            errors.append("SCHEMES 的 evolution contract 不是 ghrah.evolution/v1")
        if list(evolution.get("actions", ())) != declared:
            errors.append("SCHEMES 的 evolution 动作顺序与 Action 清单不一致")
    missing_routes = [action.value for action in Action if action not in routes]
    if missing_routes:
        errors.append(f"缺少路由行: {', '.join(missing_routes)}")
    extra_routes = [str(action) for action in routes if action not in set(Action)]
    if extra_routes:
        errors.append(f"存在未声明动作的路由行: {', '.join(extra_routes)}")
    seen_inputs: dict[type[Any], Action] = {}
    for action, row in routes.items():
        if row.action is not action:
            errors.append(f"路由 {action.value} 的行声明了不同的动作 {row.action.value}")
        if not is_dataclass(row.input_type):
            errors.append(f"路由 {action.value} 的输入 DTO 不是 dataclass")
        elif row.input_type in seen_inputs:
            errors.append(
                f"动作 {action.value} 与 {seen_inputs[row.input_type].value} 复用输入 DTO"
            )
        else:
            seen_inputs[row.input_type] = action
    missing_vo = [action.value for action in Action if action not in resolved_vo]
    if missing_vo:
        errors.append(f"缺少 VO 注册: {', '.join(missing_vo)}")
    for action, vo_type in resolved_vo.items():
        if action not in set(Action):
            errors.append(f"VO 注册表包含未知动作: {action}")
        elif not _vo_is_valid(vo_type):
            errors.append(f"动作 {action.value} 的 VO 不是 dataclass")
    if errors:
        raise EvolutionContractError("Evolution 契约校验失败: " + "; ".join(errors))
