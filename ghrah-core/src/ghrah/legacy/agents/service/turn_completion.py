"""只在获准的外部工具执行期间受理当前轮次的完成请求。"""

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass

from ghrah.legacy.ability.access import AbilityAccess
from ghrah.legacy.ability.registry import HostRoute
from ghrah.legacy.agents.entity.managed_effects import ManagedCallAddress
from ghrah.legacy.agents.entity.tool_invocation import ManagedInvocation
from ghrah.legacy.agents.service.tool_invocation import authorize_invocation
from ghrah.legacy.communication.records import DeliveryClaim
from ghrah.legacy.communication.service import MessageService
from ghrah.legacy.errors import CoreError
from ghrah.legacy.validation import text_value


@dataclass(slots=True)
class CompletionCall:
    """记录一次真实派发及宿主的选择。受理本身不改变投递状态。"""

    claim: DeliveryClaim
    invocation: ManagedInvocation
    route: HostRoute
    requested: bool = False
    summary: str | None = None


class TurnCompletions:
    """把跨任务的组件回调限定在当前执行器持有的精确调用内。"""

    def __init__(self, abilities: AbilityAccess, messages: MessageService) -> None:
        self._abilities = abilities
        self._messages = messages
        self._active: dict[ManagedCallAddress, CompletionCall] = {}

    @contextmanager
    def track(
        self, address: ManagedCallAddress, claim: DeliveryClaim, invocation: ManagedInvocation
    ) -> Iterator[CompletionCall | None]:
        """记录真实成员的宿主，转调时仍使用外层绑定和原调用位置。"""
        registry = self._abilities.registry
        if not registry.permits_turn_completion(invocation.ref):
            yield None
            return
        call = CompletionCall(claim, invocation, registry.resolve(invocation.ref))
        self._active[address] = call
        try:
            yield call
        finally:
            # 在派发任务退出前关闭回调窗口，暂停或重领都不能复用。
            del self._active[address]

    def authorize(self, call: CompletionCall) -> None:
        """受理与采用时分别验证原领取、授权和宿主是否仍然有效。"""
        if self._messages.require_claim(call.claim).delivery.pause_mode:
            raise CoreError("TURN_PAUSED", "暂停期间不能完成轮次")
        authorize_invocation(call.invocation, self._abilities, call.claim)
        if self._abilities.registry.resolve(call.invocation.ref) is not call.route:
            raise CoreError("TOOL_UNAVAILABLE", "完成请求的原宿主已被替换")

    def request(
        self,
        principal: str,
        domain_id: str,
        address: ManagedCallAddress,
        *,
        summary: str | None = None,
    ) -> bool:
        """受理原宿主的完成请求，同次调用相同参数重试返回未变更。"""
        call = self._active.get(address)
        if call is None or (
            call.route.instance.principal,
            call.route.instance.domain_id,
        ) != (principal, domain_id):
            raise CoreError("ACCESS_DENIED", "没有属于当前宿主的轮次完成调用")
        self.authorize(call)
        if summary is not None:
            text_value(summary, "完成摘要", max_length=4096)
        if call.requested:
            if call.summary != summary:
                raise CoreError("IDEMPOTENCY_CONFLICT", "同一次调用提交了不同的完成摘要")
            return False
        call.requested, call.summary = True, summary
        return True
