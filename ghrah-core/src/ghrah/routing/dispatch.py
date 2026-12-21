"""按 Action 查一次表并调用门面的唯一运行期分发器。"""

from collections.abc import Mapping
from inspect import isawaitable
from types import MappingProxyType
from typing import Any

from ghrah.entity import (
    ActionOutcome,
    CallContext,
)
from ghrah.routing.actions import Action
from ghrah.routing.codec import (
    decode_input,
    encode_output,
)
from ghrah.routing.errors import (
    InvalidActionError,
    RouteNotRegisteredError,
    RoutingError,
)
from ghrah.routing.routes import RouteSpec


class Dispatcher:
    """只持有一张只读路由表；运行期不改表、不拼装对象。"""

    def __init__(self, routes: Mapping[Action, RouteSpec]) -> None:
        """冻结传入的路由映射。"""
        self._routes: Mapping[Action, RouteSpec] = MappingProxyType(dict(routes))

    @property
    def routes(self) -> Mapping[Action, RouteSpec]:
        """返回当前只读路由表。"""
        return self._routes

    def _prepare(self, action: str | Action, arguments: object) -> tuple[RouteSpec, Any]:
        if isinstance(action, Action):
            resolved = action
        elif isinstance(action, str):
            try:
                resolved = Action(action)
            except ValueError as exc:
                raise InvalidActionError(action) from exc
        else:
            raise InvalidActionError(action)
        spec = self._routes.get(resolved)
        if spec is None:
            raise RouteNotRegisteredError(resolved)
        return spec, decode_input(spec.input_type, arguments)

    async def dispatch(
        self, action: str | Action, context: CallContext, arguments: object
    ) -> ActionOutcome:
        """解析动作、查表、解码参数、调用门面并封装统一结果。"""
        spec, payload = self._prepare(action, arguments)
        result = spec.handler(context, payload)
        if isawaitable(result):
            result = await result
        return encode_output(result)

    def dispatch_sync(
        self, action: str | Action, context: CallContext, arguments: object
    ) -> ActionOutcome:
        """供同步共享内存映射回调使用；异步门面不能走此入口。"""
        spec, payload = self._prepare(action, arguments)
        result = spec.handler(context, payload)
        if isawaitable(result):
            close = getattr(result, "close", None)
            if close is not None:
                close()
            raise RoutingError("INTERNAL_ERROR", "同步映射动作不能返回异步结果")
        return encode_output(result)
