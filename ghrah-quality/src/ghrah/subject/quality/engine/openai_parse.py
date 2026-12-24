# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""OpenAI 兼容响应的解析：Chat Completions 与 Responses 的 wire → 对话块。"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from ghrah.subject.quality.engine.chat import (
    ChatContentBlock,
    LLMResponse,
    ReasoningBlock,
    TextBlock,
    TokenUsage,
    ToolCallBlock,
    loads_tool_arguments,
)
from ghrah.subject.quality.errors import QualityEngineError

__all__ = ["parse_chat", "parse_responses"]


def _reasoning_text(item: Mapping[str, Any]) -> str:
    """从 Responses 推理项里抽取可读摘要用于诊断。"""

    parts: list[str] = []
    summary = item.get("summary")
    if isinstance(summary, list):
        for part in summary:
            if isinstance(part, dict) and isinstance(part.get("text"), str):
                parts.append(part["text"])
    content = item.get("content")
    if isinstance(content, list):
        for part in content:
            if isinstance(part, dict) and isinstance(part.get("text"), str):
                parts.append(part["text"])
    return "\n".join(parts)


def _usage_from(mapping: Mapping[str, Any]) -> TokenUsage | None:
    """从 usage 映射提取 token 用量；缺少字段时返回 ``None``。"""

    input_tokens = mapping.get("input_tokens", mapping.get("prompt_tokens"))
    output_tokens = mapping.get("output_tokens", mapping.get("completion_tokens"))
    if input_tokens is None and output_tokens is None:
        return None
    return TokenUsage(input_tokens=int(input_tokens or 0), output_tokens=int(output_tokens or 0))


def _chat_tool_calls(message: Mapping[str, Any]) -> list[ToolCallBlock]:
    """解析 Chat Completions 的 ``tool_calls``；参数非法 JSON 时保留空对象。"""

    raw_calls = message.get("tool_calls")
    if not isinstance(raw_calls, list):
        return []
    calls: list[ToolCallBlock] = []
    for index, item in enumerate(raw_calls):
        if not isinstance(item, dict):
            continue
        function = item.get("function")
        if not isinstance(function, dict):
            continue
        name = function.get("name")
        if not isinstance(name, str) or not name:
            continue
        arguments = function.get("arguments")
        parsed = (
            arguments
            if isinstance(arguments, dict)
            else loads_tool_arguments(arguments if isinstance(arguments, str) else "")
        )
        calls.append(
            ToolCallBlock(
                id=str(item.get("id") or f"call_{index}"),
                name=name,
                arguments=parsed,
            )
        )
    return calls


def parse_chat(data: Mapping[str, Any]) -> LLMResponse:
    """把 Chat Completions 响应解析成 :class:`LLMResponse`。"""

    choices = data.get("choices")
    if not isinstance(choices, list) or not choices:
        raise QualityEngineError("模型响应缺少 choices")
    first = choices[0]
    message = first.get("message") if isinstance(first, dict) else None
    if not isinstance(message, dict):
        raise QualityEngineError("模型响应缺少 message")
    blocks: list[ChatContentBlock] = []
    reasoning = message.get("reasoning_content") or message.get("reasoning")
    if isinstance(reasoning, str) and reasoning:
        blocks.append(ReasoningBlock(reasoning=reasoning))
    content = message.get("content")
    if isinstance(content, str):
        if content:
            blocks.append(TextBlock(text=content))
    elif isinstance(content, list):
        for part in content:
            if isinstance(part, dict) and isinstance(part.get("text"), str):
                blocks.append(TextBlock(text=part["text"]))
    blocks.extend(_chat_tool_calls(message))
    metadata: dict[str, Any] = {}
    finish_reason = first.get("finish_reason") if isinstance(first, dict) else None
    if finish_reason is not None:
        metadata["finish_reason"] = str(finish_reason)
    usage = data.get("usage")
    return LLMResponse(
        content_blocks=blocks,
        response_metadata=metadata,
        usage=_usage_from(usage) if isinstance(usage, dict) else None,
    )


def parse_responses(data: Mapping[str, Any]) -> LLMResponse:
    """把 Responses 响应解析成 :class:`LLMResponse`，并保留原始输出项。"""

    output = data.get("output")
    if not isinstance(output, list):
        if "choices" in data:
            return parse_chat(data)
        raise QualityEngineError("模型响应缺少 output")
    blocks: list[ChatContentBlock] = []
    raw_items: list[dict[str, Any]] = []
    for item in output:
        if not isinstance(item, dict):
            continue
        raw_items.append(dict(item))
        kind = item.get("type")
        if kind == "reasoning":
            text = _reasoning_text(item)
            if text:
                blocks.append(ReasoningBlock(reasoning=text))
        elif kind == "message":
            content = item.get("content")
            if isinstance(content, str):
                blocks.append(TextBlock(text=content))
            elif isinstance(content, list):
                for part in content:
                    if isinstance(part, dict) and part.get("type") in (
                        "output_text",
                        "text",
                        "refusal",
                    ):
                        text = part.get("text") or part.get("refusal")
                        if isinstance(text, str) and text:
                            blocks.append(TextBlock(text=text))
        elif kind == "function_call":
            name = item.get("name")
            if not isinstance(name, str) or not name:
                continue
            arguments = item.get("arguments")
            parsed = (
                arguments
                if isinstance(arguments, dict)
                else loads_tool_arguments(arguments if isinstance(arguments, str) else "")
            )
            blocks.append(
                ToolCallBlock(
                    id=str(item.get("call_id") or item.get("id") or f"call_{len(blocks)}"),
                    name=name,
                    arguments=parsed,
                )
            )
    usage = data.get("usage")
    return LLMResponse(
        content_blocks=blocks,
        response_metadata={"responses_output": raw_items},
        usage=_usage_from(usage) if isinstance(usage, dict) else None,
    )
