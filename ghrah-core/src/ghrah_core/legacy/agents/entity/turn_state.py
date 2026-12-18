"""持久轮次检查点保存的模型输入与续跑位置。"""

import json
from dataclasses import dataclass
from typing import Literal

from ghrah_core.legacy.ability.records import JsonValue
from ghrah_core.legacy.chat.actor import Message
from ghrah_core.legacy.chat.content import content_blocks
from ghrah_core.legacy.errors import CoreError

type PauseMode = Literal["soft", "hard"]


@dataclass(frozen=True, slots=True)
class ToolCall:
    """模型请求调用一个当前工具表中的名称。"""

    call_id: str
    name: str
    arguments: dict[str, JsonValue]
    visible_text: str = ""


@dataclass(frozen=True, slots=True)
class ToolResult:
    """回到模型的工具结果，与请求使用同一调用编号。"""

    call_id: str
    value: JsonValue


type ModelInput = Message | ToolCall | ToolResult


@dataclass(slots=True)
class ExecutionCheckpoint:
    """记录已采用的输入、工具结果、执行预算和可直接结算的回复。"""

    inputs: list[ModelInput]
    iterations: int = 0
    reply: str | None = None
    endpoint_revision: str | None = None
    uncompressed_history: tuple[int, int] | None = None

    def encode(self) -> str:
        """将冻结的模型输入与执行位置一起持久化。"""
        payload = [
            1,
            self.iterations,
            self.reply,
            self.endpoint_revision,
            [self._encode_input(item) for item in self.inputs],
        ]
        if self.uncompressed_history is not None:
            payload[0] = 2
            payload.append(self.uncompressed_history)
        return json.dumps(payload, ensure_ascii=False, allow_nan=False)

    @classmethod
    def decode(cls, raw: str) -> ExecutionCheckpoint:
        """读取持久化版本，无法安全继续时返回明确错误。"""
        try:
            history = None
            match json.loads(raw):
                case [1, iterations, reply, revision, list() as inputs]:
                    pass
                case [2, iterations, reply, revision, list() as inputs, [start, end]] if (
                    type(start) is int and type(end) is int and 0 <= start <= end < len(inputs)
                ):
                    history = (start, end)
                case _:
                    raise ValueError
            if (
                type(iterations) is not int
                or iterations < 0
                or (reply is not None and not isinstance(reply, str))
                or (revision is not None and not isinstance(revision, str))
                or not inputs
            ):
                raise ValueError
            return cls(
                [cls._decode_input(item) for item in inputs], iterations, reply, revision, history
            )
        except (ValueError, TypeError, CoreError) as exc:
            raise CoreError("CHECKPOINT_UNAVAILABLE", "轮次检查点无法读取") from exc

    @staticmethod
    def _encode_input(item: ModelInput) -> list:
        match item:
            case Message(role, text, blocks, room):
                return ["message", role, text, [block.wire() for block in blocks], room]
            case ToolCall(call_id, name, arguments, visible):
                return ["tool_call", call_id, name, arguments, visible]
            case ToolResult(call_id, value):
                return ["tool_result", call_id, value]

    @staticmethod
    def _decode_input(item: object) -> ModelInput:
        match item:
            case [
                "message",
                ("user" | "assistant" | "system") as role,
                str() as text,
                blocks,
                room,
            ]:
                if room is None or (
                    isinstance(room, list)
                    and len(room) == 2
                    and all(isinstance(v, str) for v in room)
                ):
                    return Message(
                        role, text, content_blocks(blocks), tuple(room) if room else None
                    )
            case [
                "tool_call",
                str() as call_id,
                str() as name,
                dict() as arguments,
                str() as visible,
            ]:
                return ToolCall(call_id, name, arguments, visible)
            case ["tool_result", str() as call_id, value]:
                return ToolResult(call_id, value)
        raise ValueError
