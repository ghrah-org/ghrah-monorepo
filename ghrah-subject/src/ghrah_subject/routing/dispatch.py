"""严格解码公开输入，将命令的写入证据与业务回包分离。"""

import json
from dataclasses import asdict, is_dataclass
from functools import partial
from inspect import iscoroutinefunction, signature
from types import MappingProxyType
from typing import get_type_hints

from ..entity.common import CallContext, CommandResult, SubjectError
from ..entity.room_dispatch import ChatResult
from ..serialization import adapter
from . import routes as declarations
from .actions import Action
from .routes import RouteSpec


def index_routes(routes: tuple[RouteSpec, ...]) -> MappingProxyType:
    """校验显式门面与独立输入输出类型，禁止重复、遗漏和同名覆盖。"""
    seen = set()
    owners = {}
    for route in routes:
        if not isinstance(route.action, Action) or route.action in seen:
            raise ValueError(f"未知或重复动作 {route.action}")
        seen.add(route.action)
        if not all(isinstance(t, type) and is_dataclass(t) for t in (route.input, route.output)):
            raise ValueError(f"{route.action} 缺少类型化输入输出")
        if (
            not iscoroutinefunction(route.handler)
            or getattr(route.handler, "__subject_action__", None) is not route.action
            or not isinstance(route.facade, type)
            or route.handler not in vars(route.facade).values()
        ):
            raise ValueError(f"{route.action} 未绑定对应的门面")
        hints = get_type_hints(route.handler)
        params = tuple(signature(route.handler).parameters.values())
        if (
            len(params) != 3
            or any(p.kind != p.POSITIONAL_OR_KEYWORD or p.default != p.empty for p in params)
            or tuple(hints.get(p.name) for p in params[1:]) != (CallContext, route.input)
            or hints.get("return") is not route.output
        ):
            raise ValueError(f"{route.action} 门面或 DTO 签名不符")
        for binding in (route.handler, route.input, route.output):
            if binding in owners:
                raise ValueError(f"{route.action} 与 {owners[binding]} 重复绑定门面或 DTO")
            owners[binding] = route.action
        adapter(route.input)
    if missing := set(Action) - seen:
        raise ValueError(f"缺少动作 {sorted(missing)}")
    return MappingProxyType({row.action.value: row for row in routes})


def output_effect(output: type, result: object) -> str:
    """按路由区分只读和写入，仅从符合声明的结果提取可靠证据。"""
    if issubclass(output, CommandResult):
        if type(result) is output and type(result.changed) is bool:
            return "EFFECT_OCCURRED" if result.changed else "NO_EFFECT"
        return "UNKNOWN"
    if issubclass(output, ChatResult):
        if type(result) is output and result.effect in ("NO_EFFECT", "EFFECT_OCCURRED"):
            return result.effect
        return "UNKNOWN"
    return "NO_EFFECT"


class InvalidOutputError(TypeError):
    """门面返回值不满足路由契约，同时保留可确认的效果。"""

    def __init__(self, output: type, result: object) -> None:
        super().__init__("门面结果不符合公开契约")
        self.effect = output_effect(output, result)


class Dispatcher:
    """每个动作只绑定一次。未知动作和错误请求不转交旧实现。"""

    def __init__(self, facades: dict[type, object | None]) -> None:
        self.routes = index_routes(declarations.ROUTES)
        handlers = {}
        for action, route in self.routes.items():
            if route.facade not in facades:
                raise ValueError(f"{action} 缺少门面装配")
            instance = facades[route.facade]
            if instance is None:
                continue
            if not isinstance(instance, route.facade):
                raise ValueError(f"{action} 门面实例不匹配")
            handlers[action] = partial(route.handler, instance)
        self._handlers = MappingProxyType(handlers)

    @property
    def enabled_actions(self) -> frozenset[str]:
        """只包含装配了实例的动作，不代表调用许可。"""
        return frozenset(self._handlers)

    def enabled(self, action: str) -> bool:
        """区分已声明但明确停用的能力与实际已绑定动作。"""
        return action in self._handlers

    async def invoke(self, ctx: CallContext, action: str, arguments: dict) -> object:
        """按启动时绑定的门面调用，输出投影由入口负责。"""
        route = self.routes.get(action)
        if route is None:
            raise SubjectError("INVALID_ARGUMENT", "未知动作")
        handler = self._handlers.get(action)
        if handler is None:
            raise SubjectError("ACCESS_DENIED", "动作未启用")
        result = await handler(ctx, route.decoder(route.input, arguments))
        if type(result) is not route.output:
            raise InvalidOutputError(route.output, result)
        try:
            # 数据类构造不会检查字段。展开后递归核对，避免信任已构造的嵌套实例。
            adapter(route.output).validate_json(
                json.dumps(asdict(result), allow_nan=False), strict=True, extra="forbid"
            )
        except (TypeError, ValueError, OverflowError, RecursionError) as exc:
            raise InvalidOutputError(route.output, result) from exc
        return result
