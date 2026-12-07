"""受管模型端口与 Chat Completions 的结构化工具编码。"""

import json
import re
from typing import TypedDict

from ghrah.ability.records import MAX_TOOL_BYTES, BoundTool, JsonValue, encode_tool_json
from ghrah.agents.turn_state import ModelInput, ToolCall, ToolResult
from ghrah.chat.actor import MAX_REPLY_BYTES, Message, ModelError
from ghrah.chat.content import content_blocks
from ghrah.errors import CoreError
from ghrah.validation import encoded_size, identifier

MAX_BATCH_CALLS = 8


class ToolDefinition(TypedDict):
    """受管工作进程可见的工具声明。"""

    name: str
    description: str
    parameters: dict[str, JsonValue]


def tool_definition(tool: BoundTool) -> ToolDefinition:
    """传递模型调用所需的声明，保留绑定身份于 Core 内。"""
    return {
        "name": tool.name,
        "description": tool.spec.description,
        "parameters": tool.spec.parameters,
    }


def read_tools(raw: object) -> tuple[ToolDefinition, ...]:
    """仅接受模型端口声明所用的结构。"""
    if not isinstance(raw, list) or len(raw) > 64:
        raise ModelError("MODEL_INVALID_INPUT")
    for item in raw:
        if (
            not isinstance(item, dict)
            or item.keys() != {"name", "description", "parameters"}
            or not _tool_name(item["name"])
            or not isinstance(item["description"], str)
            or not isinstance(item["parameters"], dict)
        ):
            raise ModelError("MODEL_INVALID_INPUT")
    if len({item["name"] for item in raw}) != len(raw):
        raise ModelError("MODEL_INVALID_INPUT")
    return tuple(raw)


def input_wire(item: ModelInput) -> dict:
    """编码待发送的模型输入，文本沿用已有的端口结构。"""
    match item:
        case Message(role, text, blocks, _):
            value = {"role": role, "text": text}
            if any(block.type != "text" for block in blocks):
                value["blocks"] = [block.wire() for block in blocks]
            return value
        case ToolCall():
            return {"tool_call": call_wire(item)}
        case ToolResult(call_id, value):
            return {"tool_result": {"call_id": call_id, "value": value}}


def read_inputs(raw: object) -> tuple[ModelInput, ...]:
    """解释文本、已接受的工具请求和与之对应的工具结果。"""
    if not isinstance(raw, list) or not raw:
        raise ModelError("MODEL_INVALID_INPUT")
    return tuple(_read_input(item) for item in raw)


def _read_input(item: object) -> ModelInput:
    if not isinstance(item, dict):
        raise ModelError("MODEL_INVALID_INPUT")
    if item.keys() == {"tool_call"}:
        return read_calls([item["tool_call"]])[0]
    if item.keys() == {"tool_result"}:
        result = item["tool_result"]
        if not isinstance(result, dict) or result.keys() != {"call_id", "value"}:
            raise ModelError("MODEL_INVALID_INPUT")
        identifier(result["call_id"], "工具调用标识")
        encode_tool_json(result["value"])
        return ToolResult(result["call_id"], result["value"])
    if (
        not {"role", "text"} <= item.keys()
        or not item.keys() <= {"role", "text", "blocks"}
        or item["role"] not in ("system", "user", "assistant")
        or not isinstance(item["text"], str)
    ):
        raise ModelError("MODEL_INVALID_INPUT")
    blocks = content_blocks(item.get("blocks", []))
    if blocks and item["role"] != "user":
        raise ModelError("MODEL_INVALID_INPUT")
    return Message(item["role"], item["text"], blocks)


def call_wire(call: ToolCall) -> dict:
    """编码模型返回的请求与其可见文本。"""
    return {
        "call_id": call.call_id,
        "name": call.name,
        "arguments": call.arguments,
        "visible_text": call.visible_text,
    }


def read_calls(raw: object) -> tuple[ToolCall, ...]:
    """校验跨进程携带的模型工具请求。"""
    if not isinstance(raw, list) or len(raw) > MAX_BATCH_CALLS:
        raise ModelError("INVALID_MODEL_OUTPUT")
    calls = []
    try:
        for item in raw:
            if (
                not isinstance(item, dict)
                or item.keys() != {"call_id", "name", "arguments", "visible_text"}
                or not _tool_name(item["name"])
                or not isinstance(item["arguments"], dict)
                or not isinstance(item["visible_text"], str)
                or encoded_size(item["visible_text"]) > MAX_REPLY_BYTES
            ):
                raise ModelError("INVALID_MODEL_OUTPUT")
            identifier(item["call_id"], "工具调用标识")
            encode_tool_json(item["arguments"])
            calls.append(ToolCall(**item))
    except (CoreError, UnicodeError, RecursionError) as exc:
        raise ModelError("INVALID_MODEL_OUTPUT") from exc
    return tuple(calls)


def read_chat_calls(message: dict) -> tuple[ToolCall, ...]:
    """解析 Chat Completions 函数调用并拒绝非对象参数。"""
    raw, visible = message.get("tool_calls"), message.get("content")
    if not isinstance(raw, list) or not 0 < len(raw) <= MAX_BATCH_CALLS:
        raise ModelError("INVALID_MODEL_OUTPUT")
    calls = []
    try:
        for index, item in enumerate(raw):
            if item["type"] != "function":
                raise ValueError
            function = item["function"]
            arguments = function["arguments"]
            if not isinstance(arguments, str) or len(arguments.encode()) > MAX_TOOL_BYTES:
                raise ValueError
            calls.append(
                {
                    "call_id": item["id"],
                    "name": function["name"],
                    "arguments": json.loads(arguments),
                    "visible_text": visible if index == 0 and visible is not None else "",
                }
            )
    except (KeyError, TypeError, ValueError, RecursionError) as exc:
        raise ModelError("INVALID_MODEL_OUTPUT") from exc
    return read_calls(calls)


def chat_dialogue(inputs: tuple[ModelInput, ...]) -> list[dict]:
    """把同一响应中的连续调用保留在一个 assistant 消息内。"""
    dialogue: list[dict] = []
    group: dict | None = None
    for item in inputs:
        if isinstance(item, ToolCall):
            if group is None:
                group = {
                    "role": "assistant",
                    "content": item.visible_text or None,
                    "tool_calls": [],
                }
                dialogue.append(group)
            group["tool_calls"].append(
                {
                    "id": item.call_id,
                    "type": "function",
                    "function": {"name": item.name, "arguments": encode_tool_json(item.arguments)},
                }
            )
            continue
        group = None
        if isinstance(item, ToolResult):
            dialogue.append(
                {
                    "role": "tool",
                    "tool_call_id": item.call_id,
                    "content": encode_tool_json(item.value),
                }
            )
        else:
            dialogue.append({"role": item.role, "content": item.text})
    return dialogue


def _tool_name(value: object) -> bool:
    return isinstance(value, str) and bool(re.fullmatch(r"[A-Za-z0-9_-]{1,64}", value))
