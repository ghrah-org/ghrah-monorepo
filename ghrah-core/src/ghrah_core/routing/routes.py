"""显式路由行与不可变路由表。"""

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any

from ghrah_core.entity import CallContext

from .actions import Action


@dataclass(frozen=True, slots=True)
class RouteSpec:
    """一个动作对应一个输入类型和一个门面处理函数。"""

    action: Action
    input_type: type[Any]
    handler: Callable[[CallContext, Any], Any]


def build_routes(rows: Iterable[RouteSpec]) -> Mapping[Action, RouteSpec]:
    """把显式路由行冻结为只读表，并在重复注册时立即失败。"""
    routes: dict[Action, RouteSpec] = {}
    for row in rows:
        if not isinstance(row, RouteSpec):
            raise TypeError("路由表只能登记 RouteSpec")
        if not isinstance(row.action, Action):
            raise TypeError("路由行的动作必须是 Action")
        if row.action in routes:
            raise ValueError(f"重复注册 Core 动作路由: {row.action.value}")
        routes[row.action] = row
    return MappingProxyType(routes)
