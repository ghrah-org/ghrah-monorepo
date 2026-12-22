"""跨层共享的中性调用上下文与结果信封。"""

from dataclasses import MISSING, dataclass, field, fields, is_dataclass
from typing import Any, Literal

Effect = Literal["NO_EFFECT", "EFFECT_OCCURRED", "UNKNOWN"]
type JsonValue = None | bool | int | float | str | list[JsonValue] | dict[str, JsonValue]


@dataclass(frozen=True, slots=True)
class DTO:
    """路由输入 DTO 的公共边界；字段由各动作自己声明，不承载业务行为。"""

    def as_wire(self) -> dict[str, Any]:
        """还原为下游旧服务的参数字典；必填字段保留 None，可选空值省略。"""
        wire: dict[str, Any] = {}
        for item in fields(self):
            value = getattr(self, item.name)
            required = item.default is MISSING and item.default_factory is MISSING
            if required or value is not None:
                wire[item.name] = value
        return wire


@dataclass(frozen=True, slots=True)
class PresenceDTO(DTO):
    """按字段是否出现区分命令的输入，保留调用方显式传入的空值。"""

    _present: frozenset[str] | None = field(default=None, init=False, repr=False)

    def as_wire(self) -> dict[str, Any]:
        """解码时只传回原请求的字段，直接构造时沿用普通 DTO 的默认规则。"""
        if self._present is None:
            return DTO.as_wire(self)
        return {
            item.name: getattr(self, item.name)
            for item in fields(self)
            if item.name in self._present
        }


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


class VO:
    """路由输出 VO 的公共边界；字段由各动作声明，并保留未建模的线上字段。"""

    __slots__ = ("_extra", "_present")

    def as_wire(self) -> dict[str, Any]:
        """还原为协议线上字典，保留解码时实际出现的字段与扩展字段。"""
        present = getattr(self, "_present", None)
        wire: dict[str, Any] = {}
        for item in fields(self):
            if present is not None and item.name not in present:
                continue
            wire[item.name] = _output_value(getattr(self, item.name))
        wire.update(getattr(self, "_extra", {}))
        return wire


def _output_value(value: Any) -> Any:
    """把输出 VO 的嵌套值还原为可与 JSON 互操作的结构。"""
    if isinstance(value, VO):
        return value.as_wire()
    if isinstance(value, list):
        return [_output_value(item) for item in value]
    if isinstance(value, tuple):
        return [_output_value(item) for item in value]
    if isinstance(value, dict):
        return {key: _output_value(item) for key, item in value.items()}
    if is_dataclass(value) and not isinstance(value, type):
        return {
            item.name: _output_value(getattr(value, item.name))
            for item in fields(value)
            if item.init
        }
    return value


@dataclass(frozen=True, slots=True)
class ActionOutcome:
    """门面返回给宿主的统一结果，隔离内核效果类型。"""

    value: Any
    effect: Effect = "NO_EFFECT"
