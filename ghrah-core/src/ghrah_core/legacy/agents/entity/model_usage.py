"""持久化模型回执的用量，在 Core 内按 Agent 和 Room 汇总。"""

from __future__ import annotations

from dataclasses import dataclass

from ghrah_core.legacy.agents.entity.turn_state import ToolCall

MAX_TOKEN_COUNT = 2**31 - 1


@dataclass(frozen=True, slots=True)
class TokenUsage:
    """单次调用的计量，缓存字段为输入的拆分。"""

    input_tokens: int
    output_tokens: int
    cache_read_tokens: int | None = None
    cache_write_tokens: int | None = None

    @staticmethod
    def _token_count(value: object) -> int | None:
        """只接受有界的非负整数计量，保留显式零值。"""
        return value if type(value) is int and 0 <= value <= MAX_TOKEN_COUNT else None

    @classmethod
    def from_wire(cls, value: object) -> TokenUsage | None:
        """校验工作进程返回的计量字段，缺项时保留无计量的回执。"""
        if not isinstance(value, dict):
            return None
        input_tokens = cls._token_count(value.get("input_tokens"))
        output_tokens = cls._token_count(value.get("output_tokens"))
        if input_tokens is None or output_tokens is None:
            return None
        return cls(
            input_tokens,
            output_tokens,
            cls._token_count(value.get("cache_read_tokens")),
            cls._token_count(value.get("cache_write_tokens")),
        )


@dataclass(frozen=True, slots=True)
class MeteredReply:
    """受信模型端口回执，可同时携带计量和输出失败原因。"""

    call_id: str
    endpoint: str | None
    model: str | None
    text: str | None
    error: str | None
    usage: TokenUsage | None
    tool_calls: tuple[ToolCall, ...] = ()
    diagnostic: str | None = None
