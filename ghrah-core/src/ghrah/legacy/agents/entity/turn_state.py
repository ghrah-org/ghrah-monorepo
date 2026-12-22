"""持久轮次检查点保存的模型输入与续跑位置。"""

import json
from dataclasses import dataclass
from typing import Literal

from ghrah.legacy.ability.records import JsonValue
from ghrah.legacy.chat.actor import Message
from ghrah.legacy.chat.content import content_blocks
from ghrah.legacy.errors import CoreError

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
    replacements: tuple[tuple[int, int, str], ...] = ()
    waiting_id: str | None = None
    skill_prompt: str | None = None

    @property
    def active_inputs(self) -> list[ModelInput]:
        """仅本轮输入参与调用去重、续跑和结束回复选择。旧检查点没有历史工具。"""
        return (
            self.inputs[self.uncompressed_history[1] :]
            if self.uncompressed_history
            else self.inputs
        )

    def model_inputs(self) -> tuple[ModelInput, ...]:
        """仅在本次请求末尾附加冻结的技能正文，避免写入对话历史。"""
        if self.skill_prompt is None:
            return tuple(self.inputs)
        return (*self.inputs, Message("user", self.skill_prompt))

    def encode(self) -> str:
        """将冻结的模型输入与执行位置一起持久化。"""
        payload = [
            1,
            self.iterations,
            self.reply,
            self.endpoint_revision,
            [_input(item) for item in self.inputs],
        ]
        if self.uncompressed_history is not None:
            payload[0] = 2
            payload.append(self.uncompressed_history)
        if self.replacements:
            payload = [3, *payload[1:5], self.uncompressed_history, self.replacements]
        if self.waiting_id:
            payload = [4, self.waiting_id, payload]
        if self.skill_prompt is not None:
            payload = [5, self.skill_prompt, payload]
        return json.dumps(payload, ensure_ascii=False, allow_nan=False)

    @classmethod
    def decode(cls, raw: str) -> ExecutionCheckpoint:
        """读取持久化版本，无法安全继续时返回明确错误。"""
        try:
            history = None
            value = json.loads(raw)
            skill_prompt = None
            match value:
                case [5, str() as text, list() as nested]:
                    skill_prompt, value = text, nested
            waiting_id = None
            match value:
                case [4, str() as request_id, list() as nested] if request_id:
                    waiting_id, value = request_id, nested
            replacements = ()
            if isinstance(value, list) and value and value[0] == 3:
                if len(value) != 7 or not isinstance(value[-1], list):
                    raise ValueError
                replacements = tuple((start, end, text) for start, end, text in value[-1])
                if any(
                    type(start) is not int
                    or type(end) is not int
                    or not 0 <= start < end
                    or not isinstance(text, str)
                    for start, end, text in replacements
                ):
                    raise ValueError
                value = [1, *value[1:5]] if value[5] is None else [2, *value[1:6]]
            match value:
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
                [_read(item) for item in inputs],
                iterations,
                reply,
                revision,
                history,
                replacements,
                waiting_id,
                skill_prompt,
            )
        except (ValueError, TypeError, CoreError) as exc:
            raise CoreError("CHECKPOINT_UNAVAILABLE", "轮次检查点无法读取") from exc


def _input(item: ModelInput) -> list:
    match item:
        case Message(role, text, blocks, room):
            return ["message", role, text, [block.wire() for block in blocks], room]
        case ToolCall(call_id, name, arguments, visible):
            return ["tool_call", call_id, name, arguments, visible]
        case ToolResult(call_id, value):
            return ["tool_result", call_id, value]


def _read(item: object) -> ModelInput:
    match item:
        case ["message", ("user" | "assistant" | "system") as role, str() as text, blocks, room]:
            if room is None or (
                isinstance(room, list) and len(room) == 2 and all(isinstance(v, str) for v in room)
            ):
                return Message(role, text, content_blocks(blocks), tuple(room) if room else None)
        case ["tool_call", str() as call_id, str() as name, dict() as arguments, str() as visible]:
            return ToolCall(call_id, name, arguments, visible)
        case ["tool_result", str() as call_id, value]:
            return ToolResult(call_id, value)
    raise ValueError
