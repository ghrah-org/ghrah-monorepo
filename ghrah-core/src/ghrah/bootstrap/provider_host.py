"""把 Kernel 上下文与回调转成 Dispatcher 调用，并映射回协议结果。"""

import sqlite3
from collections.abc import Awaitable, Callable
from typing import Any

from ghrah.entity import VO, CallContext
from ghrah.legacy.errors import CoreError
from ghrah.routing.actions import Action
from ghrah.routing.dispatch import Dispatcher
from ghrah_kernel.context import ProviderContext
from ghrah_kernel.mapping import MappingWindow
from ghrah_kernel.provider import DownloadSource, ProviderFault, ProviderResult

_INPUT_OBJECT = "agent"


class CoreProviderHost:
    """Core 的 Kernel 边界：只做上下文转换、分发和协议错误映射。"""

    def __init__(
        self,
        dispatcher: Dispatcher,
        *,
        publish_action: str = "publish",
        attachment_download: Callable[[str | None, dict], Awaitable[DownloadSource]] | None = None,
        input_action: Action = Action.PROJECT_MODEL_INPUT,
    ) -> None:
        """冻结运行期唯一分发器，以及发布和共享映射的线上动作名。"""
        if publish_action != Action.PUBLISH.value and publish_action in dispatcher.routes:
            raise ValueError(f"生命周期发布名与已有动作重复: {publish_action}")
        self._dispatcher = dispatcher
        self._publish_action = publish_action
        self._input_action = input_action
        self._attachment_download = attachment_download

    @property
    def dispatcher(self) -> Dispatcher:
        """返回只读路由表所属的分发器。"""
        return self._dispatcher

    @staticmethod
    def call_context(context: ProviderContext) -> CallContext:
        """把 Kernel 交付的 ProviderContext 投影为中立 CallContext。"""
        return CallContext(
            principal=context.principal,
            session_id=context.session_id,
            caller_domain_id=context.caller_domain_id,
            resolution_scope=context.resolution_scope,
            scheme_id=context.scheme_id,
            provider_object_id=context.provider_object_id,
            invocation_id=context.invocation_id,
            deadline=context.deadline,
            mapping_transfer=context.mapping_transfer,
        )

    def _action(self, action: str) -> str | Action:
        if action == self._publish_action:
            return Action.PUBLISH
        return action

    @staticmethod
    def _fault(exc: CoreError | sqlite3.Error) -> ProviderFault:
        if isinstance(exc, sqlite3.Error):
            return ProviderFault("STORAGE_UNAVAILABLE", "能力数据暂不可用")
        return ProviderFault(exc.code, str(exc), effect="NO_EFFECT")

    async def invoke(
        self, context: ProviderContext, action: str, arguments: object
    ) -> ProviderResult:
        """把一次 Kernel invoke 回调交给 Dispatcher 并返回显式效果。"""
        try:
            outcome = await self._dispatcher.dispatch(
                self._action(action), self.call_context(context), arguments
            )
        except (CoreError, sqlite3.Error) as exc:
            raise self._fault(exc) from exc
        value = outcome.value.as_wire() if isinstance(outcome.value, VO) else outcome.value
        return ProviderResult(value, outcome.effect)

    async def download(
        self, context: ProviderContext, action: str, arguments: dict
    ) -> DownloadSource:
        """只接纳消息资源的附件下载，沿用分块读取的调用域和租约。"""
        if (
            action != Action.ROOM_MODEL_ATTACHMENT.value
            or context.provider_object_id != "message"
            or self._attachment_download is None
        ):
            raise ProviderFault("NOT_SUPPORTED", "该 Core 资源不提供下载", effect="NO_EFFECT")
        try:
            return await self._attachment_download(context.caller_domain_id, arguments)
        except (CoreError, sqlite3.Error) as exc:
            raise self._fault(exc) from exc

    def map_input(
        self,
        context: ProviderContext,
        action: str,
        arguments: object,
        offset: int,
        target: memoryview,
    ) -> MappingWindow:
        """把一次 Kernel 共享内存映射回调交给同步 Dispatcher 路径。"""
        if action != self._input_action.value or context.provider_object_id != _INPUT_OBJECT:
            raise ProviderFault("NOT_SUPPORTED", "该 Core 资源不提供映射", effect="NO_EFFECT")
        try:
            outcome = self._dispatcher.dispatch_sync(
                self._input_action,
                self.call_context(context),
                {"arguments": arguments, "offset": offset, "target": target},
            )
        except (CoreError, sqlite3.Error) as exc:
            raise self._fault(exc) from exc
        window = outcome.value
        if isinstance(window, VO):
            window = window.as_wire()
        if not isinstance(window, MappingWindow):
            raise ProviderFault("INTERNAL_ERROR", "模型输入映射返回了无效窗口", effect="NO_EFFECT")
        return window

    def provider_schemes(self, schemes: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """按线上发布名投影 Scheme 声明，不改变路由表的规范动作身份。"""
        return [
            {
                **spec,
                "actions": [
                    self._publish_action if action == Action.PUBLISH.value else action
                    for action in spec["actions"]
                ],
            }
            for spec in schemes
        ]
