# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""显式路由行与装配期冻结。"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass, is_dataclass
from types import MappingProxyType
from typing import Any

from ghrah_evolution.routing.actions import Action
from ghrah_evolution.routing.outcome import ActionOutcome, CallContext

__all__ = ["Handler", "RouteSpec", "build_routes"]

type Handler = Callable[[CallContext, Any], Awaitable[ActionOutcome] | ActionOutcome]


@dataclass(frozen=True, slots=True)
class RouteSpec:
    """一个动作对应一个输入 DTO 与一个具名处理函数（门面方法）。"""

    action: Action
    input_type: type[Any]
    handler: Handler


def build_routes(rows: Iterable[RouteSpec]) -> Mapping[Action, RouteSpec]:
    """把显式路由行冻结为只读表；无效 DTO 或重复注册立即失败。"""
    routes: dict[Action, RouteSpec] = {}
    for row in rows:
        if not isinstance(row, RouteSpec):
            raise TypeError("路由表只能登记 RouteSpec")
        if not isinstance(row.action, Action):
            raise TypeError("路由行的动作必须是 Action")
        if not isinstance(row.input_type, type) or not is_dataclass(row.input_type):
            raise TypeError(f"路由行 {row.action.value} 必须声明 dataclass 输入 DTO")
        if not callable(row.handler):
            raise TypeError(f"路由行 {row.action.value} 的处理函数必须可调用")
        if row.action in routes:
            raise ValueError(f"重复注册 Evolution 动作路由: {row.action.value}")
        routes[row.action] = row
    return MappingProxyType(routes)
