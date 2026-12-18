"""受管对话的工具选择与持久调用记录。"""

from dataclasses import dataclass

from ghrah_core.legacy.ability.records import (
    JsonValue,
    ToolRef,
)
from ghrah_core.legacy.agents.entity.turn_state import ToolCall


@dataclass(frozen=True, slots=True)
class LogicalToolCall:
    """一次响应内的逻辑工具位置与执行状态。"""

    step: int
    position: int
    call: ToolCall
    binding_id: str | None
    target_ref: ToolRef | None
    state: str
    value: JsonValue
