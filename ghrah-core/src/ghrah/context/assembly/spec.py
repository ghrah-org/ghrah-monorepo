"""注入项的显式注册契约。"""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from ghrah.context.manager import UserTurnPhase
    from ghrah.core.hitl import PendingTurnApproval


class InjectionChannel(StrEnum):
    STABLE = "stable"
    SNAPSHOT = "snapshot"
    ONESHOT = "oneshot"
    PERSISTENT = "persistent"


class InjectionEvent(StrEnum):
    """可以登记一次性通知的运行时事件。"""

    USER_TURN_START = "user_turn_start"
    TOOL_SURFACE_CHANGED = "tool_surface_changed"


class MessagePlacement(StrEnum):
    AFTER_SYSTEM = "after_system"
    TAIL = "tail"


@dataclass(frozen=True)
class UserTurnContext:
    """当前用户轮次的编号、阶段及实时待审批项。"""

    number: int
    phase: UserTurnPhase | None = None
    pending_approvals: tuple[PendingTurnApproval, ...] = ()


@dataclass(frozen=True)
class AssemblyContext:
    read_skill_reminder: Callable[[], Awaitable[str | None]] | None
    progressive: bool = False
    session_id: str = ""
    user_turn_started_at: str | None = None
    read_user_turn_progress: Callable[[], UserTurnContext] | None = None
    read_environment: Callable[[], dict[str, Any] | None] | None = None
    read_cluster_context: Callable[[], dict[str, Any]] | None = None


@dataclass(frozen=True)
class InjectionPayload:
    text: str


type Provider = Callable[[AssemblyContext], Awaitable[InjectionPayload | None]]


@dataclass(frozen=True)
class InjectionSpec:
    name: str
    order: int
    provider: Provider
    placement: MessagePlacement = MessagePlacement.TAIL
    channel: InjectionChannel = InjectionChannel.SNAPSHOT
    trigger_on: tuple[InjectionEvent, ...] = ()

    def __post_init__(self) -> None:
        if self.trigger_on and self.channel != InjectionChannel.ONESHOT:
            raise ValueError("Trigger events are only supported for oneshot providers")
