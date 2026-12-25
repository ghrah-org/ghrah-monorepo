# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""显式路由行、输入解码与调度器。

一个动作只登记一次：动作名、输入 DTO 与处理函数同处一行；TOML 只负责声明，
真正的 ``action → 函数`` 绑定在这里，由 Provider 调用。
"""

from __future__ import annotations

import inspect
from collections.abc import Callable, Iterable, Mapping
from dataclasses import MISSING, dataclass, fields, is_dataclass
from types import MappingProxyType, UnionType
from typing import Any, get_args, get_origin, get_type_hints

from ghrah_evolution.actions import Action
from ghrah_evolution.service import EvolutionService

__all__ = ["Dispatcher", "RouteSpec", "build_routes", "decode_input"]

type Effect = str
"""``NO_EFFECT`` 或 ``EFFECT_OCCURRED``，由路由行显式声明。"""

type Handler = Callable[[EvolutionService, Any], Any]


@dataclass(frozen=True, slots=True)
class RouteSpec:
    """一个动作对应一个输入 DTO、一个处理函数和一份效果声明。"""

    action: Action
    input_type: type[Any]
    handler: Handler
    effect: Effect


def build_routes(rows: Iterable[RouteSpec]) -> Mapping[Action, RouteSpec]:
    """把显式路由行冻结为只读表，无效 DTO 或重复注册立即失败。"""
    routes: dict[Action, RouteSpec] = {}
    for row in rows:
        if not isinstance(row, RouteSpec):
            raise TypeError("路由表只能登记 RouteSpec")
        if not isinstance(row.action, Action):
            raise TypeError("路由行的动作必须是 Action")
        if not isinstance(row.input_type, type) or not is_dataclass(row.input_type):
            raise TypeError(f"路由行 {row.action.value} 必须声明 dataclass 输入 DTO")
        if row.effect not in {"NO_EFFECT", "EFFECT_OCCURRED"}:
            raise ValueError(f"路由行 {row.action.value} 的效果声明无效: {row.effect}")
        if row.action in routes:
            raise ValueError(f"重复注册 Evolution 动作路由: {row.action.value}")
        routes[row.action] = row
    return MappingProxyType(routes)


def decode_input(input_type: type[Any], arguments: object) -> Any:
    """把调用方传入的 JSON 对象解码成输入 DTO；多余或缺失字段立即失败。"""
    if arguments is None:
        arguments = {}
    if not isinstance(arguments, dict):
        raise ValueError("动作参数必须是对象")
    return _decode_dataclass(input_type, arguments)


def _decode_dataclass(input_type: type[Any], payload: Mapping[str, Any]) -> Any:
    declared = {field.name: field for field in fields(input_type)}
    hints = get_type_hints(input_type)
    unknown = set(payload) - set(declared)
    if unknown:
        raise ValueError(f"未知参数: {', '.join(sorted(unknown))}")
    values: dict[str, Any] = {}
    missing: list[str] = []
    for name, field in declared.items():
        if name in payload:
            values[name] = _decode_value(hints[name], payload[name], name)
        elif field.default is MISSING and field.default_factory is MISSING:
            missing.append(name)
    if missing:
        raise ValueError(f"缺少参数: {', '.join(missing)}")
    return input_type(**values)


def _decode_value(annotation: Any, value: Any, name: str) -> Any:
    origin = get_origin(annotation)
    if origin is UnionType:
        members = [item for item in get_args(annotation) if item is not type(None)]
        if value is None:
            return None
        if len(members) != 1:
            raise ValueError(f"参数 {name} 的联合类型不受支持")
        return _decode_value(members[0], value, name)
    if origin is tuple or origin is list:
        members = get_args(annotation)
        item_type = members[0] if members else Any
        if not isinstance(value, (list, tuple)):
            raise ValueError(f"参数 {name} 必须是数组")
        return tuple(_decode_value(item_type, item, name) for item in value)
    if isinstance(annotation, type) and is_dataclass(annotation):
        if not isinstance(value, dict):
            raise ValueError(f"参数 {name} 必须是对象")
        return _decode_dataclass(annotation, value)
    if annotation is Any:
        return value
    if isinstance(annotation, type) and not isinstance(value, annotation):
        raise ValueError(f"参数 {name} 类型应为 {annotation.__name__}")
    return value


class Dispatcher:
    """按路由表执行动作；同步与异步处理函数都受支持。"""

    def __init__(self, service: EvolutionService, routes: Mapping[Action, RouteSpec]) -> None:
        self._service = service
        self._routes = routes

    @property
    def actions(self) -> tuple[str, ...]:
        """已登记的动作名，供 Provider 与声明的动作集合比对。"""
        return tuple(row.action.value for row in self._routes.values())

    def route(self, action: str | Action) -> RouteSpec:
        """取一个动作的路由行；未登记即失败。"""
        try:
            frozen = Action(action)
        except ValueError as exc:
            raise ValueError(f"未登记的动作: {action}") from exc
        try:
            return self._routes[frozen]
        except KeyError as exc:
            raise ValueError(f"未登记的动作: {action}") from exc

    async def dispatch(self, action: str | Action, arguments: object) -> tuple[Any, Effect]:
        """执行动作并返回结果与声明的效果。"""
        spec = self.route(action)
        payload = decode_input(spec.input_type, arguments)
        result = spec.handler(self._service, payload)
        if inspect.isawaitable(result):
            result = await result
        return result, spec.effect
