# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""OpenAI 兼容协议的 wire 转换：对话块 ↔ 请求体与响应解析。

这里不发起网络请求；HTTP 生命周期与错误映射见 :mod:`openai`。
"""

from __future__ import annotations

import json
from typing import Any

from ghrah.subject.quality.engine.chat import (
    ChatContentBlock,
    ChatMessage,
    ReasoningBlock,
    TextBlock,
    ToolCallBlock,
    ToolResultBlock,
)
from ghrah.subject.quality.engine.openai_parse import parse_chat, parse_responses
from ghrah.subject.quality.errors import QualityEngineError

__all__ = [
    "CHAT_COMPLETIONS",
    "RESPONSES",
    "SUPPORTED_FORMATS",
    "chat_messages",
    "chat_tool_arguments",
    "normalise_base_url",
    "parse_chat",
    "parse_responses",
    "responses_input",
    "responses_tools",
    "secret_text",
    "text_of",
    "tool_schemas",
]


CHAT_COMPLETIONS = "openai.chat_completions"
RESPONSES = "openai.responses"
SUPPORTED_FORMATS = frozenset({CHAT_COMPLETIONS, RESPONSES})
_DEFAULT_TIMEOUT_S = 300.0
_MAX_ERROR_BODY = 1200


def secret_text(value: Any) -> str:
    """兼容 ``SecretStr``、普通字符串与 ``None`` 的秘密值读取。"""

    if value is None:
        return ""
    getter = getattr(value, "get_secret_value", None)
    if callable(getter):
        return str(getter())
    return str(value)


def normalise_base_url(base_url: str, api_format: str) -> str:
    """去掉末尾斜杠与已填写的端点路径，返回 API 根地址。"""

    base = (base_url or "").strip().rstrip("/")
    if not base:
        raise ValueError("模型端点缺少 base_url")
    suffixes = ("/chat/completions", "/responses")
    for suffix in suffixes:
        if base.endswith(suffix):
            base = base[: -len(suffix)].rstrip("/")
            break
    expected = "/chat/completions" if api_format == CHAT_COMPLETIONS else "/responses"
    return base + expected


def text_of(blocks: list[ChatContentBlock], *, include_reasoning: bool = False) -> str:
    """拼接消息里的文本块，可选包含推理块。"""

    parts: list[str] = []
    for block in blocks:
        if isinstance(block, TextBlock):
            parts.append(block.text)
        elif include_reasoning and isinstance(block, ReasoningBlock):
            parts.append(block.reasoning)
    return "".join(parts)


def tool_schemas(tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """把工具声明归一成 ``{"type": "function", "function": {...}}`` 形状。"""

    normalised: list[dict[str, Any]] = []
    for tool in tools:
        if not isinstance(tool, dict):
            continue
        if isinstance(tool.get("function"), dict):
            normalised.append(tool)
            continue
        function = {
            "name": tool.get("name", ""),
            "description": tool.get("description", ""),
            "parameters": tool.get("parameters", {"type": "object", "properties": {}}),
        }
        normalised.append({"type": "function", "function": function})
    return normalised


def responses_tools(tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """把 Chat 形状的函数声明转换成 Responses 的扁平函数工具。"""

    converted: list[dict[str, Any]] = []
    for tool in tool_schemas(tools):
        function = tool["function"]
        converted.append(
            {
                "type": "function",
                "name": function.get("name", ""),
                "description": function.get("description", ""),
                "parameters": function.get("parameters", {"type": "object", "properties": {}}),
            }
        )
    return converted


def chat_tool_arguments(arguments: dict[str, Any]) -> str:
    """把工具参数编码成 Chat Completions 要求的历史字符串。"""

    return json.dumps(arguments, ensure_ascii=False, separators=(",", ":"))


def chat_messages(messages: list[ChatMessage]) -> list[dict[str, Any]]:
    """把对话转换成 Chat Completions 的 ``messages``。"""

    wire: list[dict[str, Any]] = []
    for message in messages:
        role = message.role
        if role == "system":
            wire.append({"role": "system", "content": text_of(message.content_blocks)})
        elif role == "user":
            wire.append({"role": "user", "content": text_of(message.content_blocks)})
        elif role in ("ai", "assistant"):
            calls = [block for block in message.content_blocks if isinstance(block, ToolCallBlock)]
            text = text_of(message.content_blocks)
            entry: dict[str, Any] = {"role": "assistant"}
            if calls:
                entry["content"] = text or None
                entry["tool_calls"] = [
                    {
                        "id": call.id,
                        "type": "function",
                        "function": {
                            "name": call.name,
                            "arguments": chat_tool_arguments(call.arguments),
                        },
                    }
                    for call in calls
                ]
            else:
                entry["content"] = text
            wire.append(entry)
        elif role == "tool":
            result_blocks = [
                block for block in message.content_blocks if isinstance(block, ToolResultBlock)
            ]
            if not result_blocks:
                result_blocks = [
                    ToolResultBlock(
                        content=text_of(message.content_blocks),
                        tool_call_id=str(message.metadata.get("call_id", "")),
                    )
                ]
            for block in result_blocks:
                call_id = block.tool_call_id or str(message.metadata.get("call_id", ""))
                wire.append({"role": "tool", "tool_call_id": call_id, "content": block.content})
        else:
            raise QualityEngineError(f"不支持的对话角色: {role}")
    return wire


def responses_input(
    messages: list[ChatMessage],
) -> tuple[list[dict[str, Any]], str | None]:
    """把对话转换成 Responses 的 ``input`` 项与 ``instructions``。"""

    items: list[dict[str, Any]] = []
    instructions: list[str] = []
    for message in messages:
        role = message.role
        if role == "system":
            text = text_of(message.content_blocks)
            if text:
                instructions.append(text)
            continue
        if role == "user":
            items.append({"role": "user", "content": text_of(message.content_blocks)})
            continue
        if role in ("ai", "assistant"):
            raw = message.metadata.get("responses_output")
            if isinstance(raw, list) and raw:
                items.extend(dict(item) for item in raw if isinstance(item, dict))
                continue
            text = text_of(message.content_blocks)
            if text:
                items.append({"role": "assistant", "content": text})
            for block in message.content_blocks:
                if isinstance(block, ToolCallBlock):
                    items.append(
                        {
                            "type": "function_call",
                            "call_id": block.id,
                            "name": block.name,
                            "arguments": chat_tool_arguments(block.arguments),
                        }
                    )
            continue
        if role == "tool":
            for block in message.content_blocks:
                if isinstance(block, ToolResultBlock):
                    call_id = block.tool_call_id or str(message.metadata.get("call_id", ""))
                    items.append(
                        {
                            "type": "function_call_output",
                            "call_id": call_id,
                            "output": block.content,
                        }
                    )
                elif isinstance(block, TextBlock):
                    call_id = str(message.metadata.get("call_id", ""))
                    items.append(
                        {
                            "type": "function_call_output",
                            "call_id": call_id,
                            "output": block.text,
                        }
                    )
            continue
        raise QualityEngineError(f"不支持的对话角色: {role}")
    return items, "\n".join(instructions) or None
