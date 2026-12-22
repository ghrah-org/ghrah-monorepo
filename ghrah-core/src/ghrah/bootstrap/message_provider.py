"""兼容旧 Kernel Provider 调用约定的装配层适配器。"""

from inspect import signature

from ghrah.entity.messages import (
    COMMIT,
    GET,
    GET_SENT,
    READ_INPUT,
    RESPOND_INPUT,
    SEND,
    SEND_FROM,
)
from ghrah.independent_ask import IndependentAsk
from ghrah.legacy.errors import CoreError
from ghrah.service.messages import MessageService
from ghrah_kernel.provider import ProviderResult


class MessageProvider:
    """旧宿主进程内适配器；业务规则已归 ``MessageService``。"""

    def __init__(
        self,
        core: object,
        service: MessageService | None = None,
        *,
        ask: IndependentAsk | None = None,
    ) -> None:
        """绑定既有 Core 服务；测试可注入替身应用服务。"""
        self._ask = ask
        self._service = service or MessageService(core)
        self._handlers = {
            SEND: self._service.send,
            GET: self._service.get,
            SEND_FROM: self._service.send_from,
            GET_SENT: self._service.get_sent,
            COMMIT: self._service.commit,
        }

    def invoke(self, principal: str, action: str, arguments: dict) -> ProviderResult:
        """绑定可信主体，拒绝额外字段或缺失的消息地址。"""
        handler = self._handlers.get(action)
        if self._ask is not None and action in (READ_INPUT, RESPOND_INPUT):
            handler = self._ask.read if action == READ_INPUT else self._ask.respond
        if handler is None:
            raise CoreError("NOT_SUPPORTED", "该宿主没有装配此消息动作")
        try:
            signature(handler).bind(principal, **arguments)
        except TypeError as exc:
            raise CoreError("INVALID_ARGUMENT", "消息请求参数无效") from exc
        outcome = handler(principal, **arguments)
        if isinstance(outcome, ProviderResult):
            return outcome
        return ProviderResult(outcome.value, outcome.effect)
