"""严格解码公开输入，只序列化查询返回的数据对象。"""

import json
from dataclasses import fields, is_dataclass
from functools import cache
from inspect import iscoroutinefunction, signature
from types import MappingProxyType
from typing import get_type_hints

from pydantic import TypeAdapter

from ..entity.common import CallContext, SubjectError
from ..entity.template_config import JsonObject
from .actions import Action
from .facades.templates import TemplateFacade
from .routes import ROUTES, RouteSpec


def _value(value: object) -> object:
    if isinstance(value, JsonObject):
        return json.loads(value.encoded)
    if isinstance(value, tuple):
        return [_value(item) for item in value]
    if is_dataclass(value):
        return encode(value)
    if value is None or type(value) in (str, int, float, bool):
        return value
    raise TypeError("输出包含未声明的业务类型")


def encode(result: object) -> dict:
    """只沿声明字段展开，两个兼容扩展还原原 JSON。"""
    return {field.name: _value(getattr(result, field.name)) for field in fields(result)}


@cache
def _adapter(model: type) -> TypeAdapter:
    return TypeAdapter(model)


def index_routes(routes: tuple[RouteSpec, ...]) -> MappingProxyType:
    """校验显式门面与独立输入输出类型，禁止重复、遗漏和同名覆盖。"""
    seen = set()
    for route in routes:
        if not isinstance(route.action, Action) or route.action in seen:
            raise ValueError(f"未知或重复动作 {route.action}")
        seen.add(route.action)
        if not all(isinstance(t, type) and is_dataclass(t) for t in (route.input, route.output)):
            raise ValueError(f"{route.action} 缺少类型化输入输出")
        if not iscoroutinefunction(route.handler) or route not in ROUTES:
            raise ValueError(f"{route.action} 未绑定对应的查询门面")
        hints = get_type_hints(route.handler)
        params = tuple(signature(route.handler).parameters.values())
        if (
            len(params) != 3
            or any(p.kind != p.POSITIONAL_OR_KEYWORD or p.default != p.empty for p in params)
            or tuple(hints.get(p.name) for p in params[1:]) != (CallContext, route.input)
            or hints.get("return") is not route.output
        ):
            raise ValueError(f"{route.action} 门面或 DTO 签名不符")
        _adapter(route.input)
    if missing := set(Action) - seen:
        raise ValueError(f"缺少动作 {sorted(missing)}")
    return MappingProxyType({row.action.value: row for row in routes})


class Dispatcher:
    """每个动作只绑定一次。未知动作和错误请求不转交旧实现。"""

    def __init__(self, facade: TemplateFacade, routes: tuple[RouteSpec, ...] = ROUTES) -> None:
        self.routes = index_routes(routes)
        self._facade = facade

    async def invoke(self, ctx: CallContext, action: str, arguments: dict) -> dict:
        """递归拒绝额外字段和宽松类型转换。"""
        route = self.routes.get(action)
        if route is None:
            raise SubjectError("INVALID_ARGUMENT", "未知查询动作")
        if not isinstance(arguments, dict):
            raise SubjectError("INVALID_ARGUMENT", "请求参数必须为对象")
        try:
            request = _adapter(route.input).validate_json(
                json.dumps(arguments, allow_nan=False), strict=True, extra="forbid"
            )
        except (ValueError, TypeError, RecursionError) as exc:
            raise SubjectError("INVALID_ARGUMENT", "查询参数无效") from exc
        result = await route.handler(self._facade, ctx, request)
        if type(result) is not route.output:
            raise TypeError(f"{action} 门面返回类型不符")
        return encode(result)
