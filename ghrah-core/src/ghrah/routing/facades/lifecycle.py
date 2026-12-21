"""生命周期发布的薄门面。"""

from collections.abc import Awaitable, Callable
from typing import Any

from ghrah.entity import (
    ActionOutcome,
    CallContext,
)
from ghrah.entity.lifecycle import PublishDTO
from ghrah.legacy.errors import CoreError
from ghrah.routing.actions import Action
from ghrah.routing.facades.base import as_outcome
from ghrah.routing.routes import RouteSpec


class LifecycleFacade:
    """只做管理员入口检查并转调注入的发布函数。"""

    def __init__(
        self, publish: Callable[[dict[str, Any]], Awaitable[Any]], administrator: str
    ) -> None:
        """注入已绑定调用者的发布函数与管理员主体。"""
        self._publish = publish
        self._administrator = administrator

    def routes(self) -> tuple[RouteSpec, ...]:
        """显式列出生命周期发布动作路由。"""
        return (RouteSpec(Action.PUBLISH, PublishDTO, self.publish),)

    async def publish(self, context: CallContext, arguments: PublishDTO) -> ActionOutcome:
        """发布 Core 受管构件到观测壳。"""
        if context.principal != self._administrator:
            raise CoreError("ACCESS_DENIED", "需要系统管理权限")
        return as_outcome(await self._publish(dict(arguments.as_wire())), Action.PUBLISH)
