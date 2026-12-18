"""路由层唯一的原始参数入口；P1 以只读通用 DTO 承载旧服务参数。"""

from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any

from entity import ActionOutcome

from routing.errors import (
    InvalidArgumentsError,
    RoutingError,
)


@dataclass(frozen=True, slots=True)
class RawArguments:
    """尚未收敛为分动作类型化 DTO 的只读参数集合。"""

    values: Mapping[str, Any]


def decode_input(input_type: type[Any], arguments: object) -> Any:
    """把协议参数解码为路由行声明的输入类型。"""
    if input_type is RawArguments:
        if not isinstance(arguments, Mapping):
            raise InvalidArgumentsError
        return RawArguments(MappingProxyType(dict(arguments)))
    raise InvalidArgumentsError(f"不支持的 Core 动作输入类型: {input_type!r}")


def encode_output(result: object) -> ActionOutcome:
    """确认门面返回统一的 ActionOutcome，而不是裸 dict 或内核结果。"""
    if not isinstance(result, ActionOutcome):
        raise RoutingError("INTERNAL_ERROR", "Core 门面必须返回 ActionOutcome")
    return result
