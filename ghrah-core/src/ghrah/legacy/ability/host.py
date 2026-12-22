"""能力宿主协议。宿主描述其供给，受信适配器补齐调用上下文。"""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Protocol

from ghrah.legacy.ability.records import JsonValue, ToolRef
from ghrah.legacy.agents.entity.managed_effects import ManagedCallAddress
from ghrah.legacy.agents.entity.tool_approval import ExecutionPlan
from ghrah.legacy.errors import CoreError


@dataclass(frozen=True, slots=True)
class HostOffer:
    """引用已核定的定义，成员名称不能代替发布者身份。"""

    contract: str
    refs: tuple[ToolRef, ...]

    def __post_init__(self) -> None:
        if (
            not isinstance(self.contract, str)
            or not self.contract
            or not isinstance(self.refs, tuple)
            or not all(isinstance(ref, ToolRef) for ref in self.refs)
        ):
            raise CoreError("INVALID_ARGUMENT", "宿主必须声明契约和精确成员引用")


@dataclass(frozen=True, slots=True)
class HostCall:
    """将可信领取地址和授权复核与模型参数分开。"""

    ref: ToolRef
    address: ManagedCallAddress
    arguments: dict[str, JsonValue]
    authorize: Callable[[], None]
    approval: ExecutionPlan | None = None
    tool_call_id: str | None = None
    caller_domain_id: str | None = None


class AbilityHost(Protocol):
    """本地对象或远端代理提供能力的最小契约。"""

    def describe(self) -> HostOffer:
        """返回宿主承接的精确成员。"""
        ...

    async def invoke(self, call: HostCall) -> JsonValue:
        """执行已经由受信适配器核定身份的调用。"""
        ...


type ComponentExecute = Callable[
    [ToolRef, ManagedCallAddress, dict[str, JsonValue], ExecutionPlan | None, Callable[[], None]],
    Awaitable[JsonValue],
]
type ComponentPlan = Callable[[ToolRef, ManagedCallAddress, dict[str, JsonValue]], Awaitable[dict]]


@dataclass(frozen=True, slots=True)
class CallbackHost:
    """将既有 Kernel 或进程内执行回调适配到宿主协议。"""

    offer: HostOffer
    execute: ComponentExecute

    def describe(self) -> HostOffer:
        """提供执行器已声明的成员。"""
        return self.offer

    async def invoke(self, call: HostCall) -> JsonValue:
        """在实际派发时继续使用原授权回调。"""
        return await self.execute(
            call.ref, call.address, call.arguments, call.approval, call.authorize
        )
