"""跨层共享的中性调用上下文与结果信封。"""

from dataclasses import dataclass
from typing import Any, Literal

Effect = Literal["NO_EFFECT", "EFFECT_OCCURRED", "UNKNOWN"]
type JsonValue = None | bool | int | float | str | list[JsonValue] | dict[str, JsonValue]


@dataclass(frozen=True, slots=True)
class CallContext:
    """承载一次调用的主体与目标，不携带协议对象或业务参数。"""

    principal: str
    session_id: str
    caller_domain_id: str | None
    resolution_scope: str | None
    scheme_id: str
    provider_object_id: str
    invocation_id: str | None = None
    deadline: float | None = None
    mapping_transfer: str | None = None

    @classmethod
    def for_test(
        cls,
        *,
        principal: str = "test-user",
        session_id: str = "test-session",
        caller_domain_id: str | None = "test-domain",
        resolution_scope: str | None = None,
        scheme_id: str = "agent",
        provider_object_id: str = "agent",
    ) -> CallContext:
        """构造稳定的测试调用上下文。"""
        return cls(
            principal=principal,
            session_id=session_id,
            caller_domain_id=caller_domain_id,
            resolution_scope=resolution_scope,
            scheme_id=scheme_id,
            provider_object_id=provider_object_id,
        )


@dataclass(frozen=True, slots=True)
class ActionOutcome:
    """门面返回给宿主的统一结果，隔离内核效果类型。"""

    value: Any
    effect: Effect = "NO_EFFECT"
