# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

from __future__ import annotations

import json
import logging
from collections.abc import AsyncIterator
from dataclasses import replace
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

from ghrah.chat.content import (
    AudioBlock,
    ErrorBlock,
    FileBlock,
    ImageBlock,
    ReasoningBlock,
    TextBlock,
    ToolCallBlock,
    ToolCallChunkBlock,
    expand_video_blocks,
)
from ghrah.chat.format import ChatFormat, LLMResponse, LLMStreamEvent
from ghrah.chat.message import ChatMessage
from ghrah.types.tokens import TokenUsage

if TYPE_CHECKING:
    from ghrah.types.config_types import ModelOverrides

logger = logging.getLogger(__name__)


def _item(value: Any, name: str, default: Any = None) -> Any:
    """读取 SDK 对象或 dict 上的字段。"""
    if isinstance(value, dict):
        return value.get(name, default)
    return getattr(value, name, default)


async def _aclose(stream: Any) -> None:
    """关闭 SDK 流；没有 close 的测试替身直接跳过。"""
    close = getattr(stream, "close", None)
    if not callable(close):
        return
    result = close()
    if hasattr(result, "__await__"):
        await result


class OpenAIFormat(ChatFormat):
    def __init__(
        self,
        model: str = "",
        api_key: str | None = None,
        base_url: str | None = None,
        temperature: float | None = 0.7,
        max_tokens: int | None = None,
        top_p: float | None = None,
        connection_options: dict[str, Any] | None = None,
        **kwargs: Any,
    ) -> None:
        super().__init__()
        self._model = model
        self._api_key = api_key
        self._base_url = base_url
        self._temperature = temperature
        self._max_tokens = max_tokens
        self._top_p = top_p
        self._top_k: int | None = None
        self._client: Any = None
        self._connection_options = dict(connection_options or {})

    @property
    def model(self) -> str:
        return self._model

    def apply_model_overrides(self, overrides: ModelOverrides) -> None:

        super().apply_model_overrides(overrides)
        if overrides.top_k is not None:
            self._top_k = overrides.top_k

    def _get_client(self) -> Any:
        if self._client is None:
            import openai

            kwargs: dict[str, Any] = dict(self._connection_options)
            if self._api_key:
                kwargs["api_key"] = self._api_key
            if self._base_url:
                kwargs["base_url"] = self._base_url
            self._client = openai.AsyncOpenAI(**kwargs)
        return self._client

    def _completion_kwargs(
        self,
        messages: list[ChatMessage],
        tools: list[dict[str, Any]] | None,
        extra_params: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """组装 chat.completions 请求。``stream`` 不从扩展参数进入。"""
        client = self._get_client()
        api_kwargs: dict[str, Any] = {
            "model": self._model,
            "messages": self._format_messages(messages),
        }
        if self._max_tokens is not None:
            api_kwargs["max_tokens"] = self._max_tokens
        if self._top_p is not None:
            api_kwargs["top_p"] = self._top_p
        if self._temperature is not None:
            api_kwargs["temperature"] = self._temperature
        effective_tools = tools if tools is not None else self._tools
        if effective_tools:
            api_kwargs["tools"] = self._format_tools(effective_tools)
        if self._top_k is not None:
            api_kwargs["top_k"] = self._top_k
        return self._request_kwargs(
            api_kwargs,
            client.chat.completions.create,
            extra_params,
        )

    async def generate(
        self,
        messages: list[ChatMessage],
        tools: list[dict[str, Any]] | None = None,
    ) -> LLMResponse:
        client = self._get_client()
        response = await client.chat.completions.create(**self._completion_kwargs(messages, tools))
        return self._parse_response(response)

    async def stream(
        self,
        messages: list[ChatMessage],
        tools: list[dict[str, Any]] | None = None,
    ) -> AsyncIterator[LLMStreamEvent]:
        """把 Chat Completions 的 SSE 增量映射为内容块，并在结束时给出完整响应。

        终态响应复用 ``_parse_response``，因此与一次非流式 ``generate()`` 的解析一致。
        任何退出路径都关闭 SDK 流；取消不包装成普通错误。
        """
        client = self._get_client()
        extra = {key: value for key, value in self._extra_params.items() if key != "stream"}
        kwargs = self._completion_kwargs(messages, tools, extra)
        kwargs["stream"] = True
        kwargs["stream_options"] = {"include_usage": True}
        sdk_stream = await client.chat.completions.create(**kwargs)
        assembled_text = ""
        assembled_reasoning = ""
        tool_slots: dict[int, dict[str, str]] = {}
        finish_reason: str | None = None
        usage: Any = None
        model_name: str | None = None
        try:
            async for chunk in sdk_stream:
                model_value = _item(chunk, "model")
                if model_value:
                    model_name = str(model_value)
                chunk_usage = _item(chunk, "usage")
                if chunk_usage is not None:
                    usage = chunk_usage
                for choice in _item(chunk, "choices") or []:
                    reason = _item(choice, "finish_reason")
                    if reason:
                        finish_reason = str(reason)
                    delta = _item(choice, "delta")
                    if delta is None:
                        continue
                    content = _item(delta, "content")
                    if content:
                        assembled_text += str(content)
                        yield LLMStreamEvent(block=TextBlock(text=str(content)))
                    reasoning = _item(delta, "reasoning_content")
                    if reasoning:
                        assembled_reasoning += str(reasoning)
                        yield LLMStreamEvent(block=ReasoningBlock(reasoning=str(reasoning)))
                    for tool_call in _item(delta, "tool_calls") or []:
                        index = _item(tool_call, "index", 0)
                        index = 0 if index is None else int(index)
                        slot = tool_slots.setdefault(index, {"id": "", "name": "", "arguments": ""})
                        tool_id = _item(tool_call, "id")
                        function = _item(tool_call, "function")
                        name = _item(function, "name") if function is not None else None
                        arguments = _item(function, "arguments") if function is not None else None
                        if tool_id:
                            slot["id"] = str(tool_id)
                        if name:
                            slot["name"] += str(name)
                        if arguments:
                            slot["arguments"] += str(arguments)
                        yield LLMStreamEvent(
                            block=ToolCallChunkBlock(
                                index=index,
                                id=str(tool_id) if tool_id else None,
                                name=str(name) if name else None,
                                arguments_chunk=str(arguments) if arguments else "",
                            )
                        )
            message = SimpleNamespace(
                content=assembled_text or None,
                tool_calls=[
                    SimpleNamespace(
                        id=tool_slots[index]["id"],
                        function=SimpleNamespace(
                            name=tool_slots[index]["name"],
                            arguments=tool_slots[index]["arguments"] or "{}",
                        ),
                    )
                    for index in sorted(tool_slots)
                ]
                or None,
                reasoning_content=assembled_reasoning or None,
            )
            response = SimpleNamespace(
                choices=[SimpleNamespace(message=message, finish_reason=finish_reason or "stop")],
                model=model_name or self._model,
                usage=usage,
            )
            yield LLMStreamEvent(response=self._parse_response(response))
        finally:
            await _aclose(sdk_stream)

    def _format_messages(self, messages: list[ChatMessage]) -> list[dict[str, Any]]:
        result: list[dict[str, Any]] = []
        for msg in messages:
            msg = replace(msg, content_blocks=expand_video_blocks(msg.content_blocks))
            role = "assistant" if msg.role == "ai" else msg.role
            formatted = self._format_single_message(msg, role)
            if isinstance(formatted, list):
                result.extend(formatted)
            else:
                result.append(formatted)
        return result

    def _format_single_message(
        self, msg: ChatMessage, role: str
    ) -> dict[str, Any] | list[dict[str, Any]]:
        if msg.role == "tool":
            results = msg.tool_results
            if results:
                return {
                    "role": "tool",
                    "tool_call_id": results[0].tool_call_id,
                    "content": results[0].content,
                }
            return {"role": "tool", "tool_call_id": "", "content": ""}

        has_multimodal = any(
            isinstance(b, (ImageBlock, AudioBlock, FileBlock)) for b in msg.content_blocks
        )

        if not has_multimodal and not msg.has_tool_calls:
            text_parts = []
            for b in msg.content_blocks:
                if isinstance(b, TextBlock):
                    text_parts.append(b.text)
                elif isinstance(b, ReasoningBlock):
                    pass
            content = "".join(text_parts) or None
            d: dict[str, Any] = {"role": role, "content": content}

            reasoning_blocks = msg.find_blocks(ReasoningBlock)
            if reasoning_blocks and msg.role == "ai":
                d["reasoning_content"] = reasoning_blocks[0].reasoning

            tool_calls_list = msg.tool_calls
            if tool_calls_list and msg.role == "ai":
                d["tool_calls"] = [
                    {
                        "id": tc.id,
                        "type": "function",
                        "function": {
                            "name": tc.name,
                            "arguments": json.dumps(tc.arguments, ensure_ascii=False),
                        },
                    }
                    for tc in tool_calls_list
                ]
            return d

        content_parts: list[dict[str, Any]] = []
        for b in msg.content_blocks:
            if isinstance(b, TextBlock):
                content_parts.append({"type": "text", "text": b.text})
            elif isinstance(b, ReasoningBlock):
                pass
            elif isinstance(b, ImageBlock):
                if b.url:
                    content_parts.append(
                        {
                            "type": "image_url",
                            "image_url": {"url": b.url},
                        }
                    )
                elif b.base64:
                    img_part: dict[str, Any] = {
                        "type": "image_url",
                        "image_url": {
                            "url": f"data:{b.mime_type or 'image/png'};base64,{b.base64}"
                        },
                    }
                    content_parts.append(img_part)
            elif isinstance(b, AudioBlock):
                content_parts.append(
                    {
                        "type": "input_audio",
                        "input_audio": {
                            "data": b.data,
                            "format": b.mime_type.split("/")[-1] if b.mime_type else "wav",
                        },
                    }
                )
            elif isinstance(b, FileBlock):
                file_part: dict[str, Any] = {
                    "type": "file",
                    "file": {},
                }
                if b.base64:
                    file_part["file"]["file_data"] = (
                        f"data:{b.mime_type or 'application/octet-stream'};base64,{b.base64}"
                    )
                if b.filename:
                    file_part["file"]["filename"] = b.filename
                content_parts.append(file_part)

        result_dict: dict[str, Any] = {"role": role, "content": content_parts}

        reasoning_blocks = msg.find_blocks(ReasoningBlock)
        if reasoning_blocks and msg.role == "ai":
            result_dict["reasoning_content"] = reasoning_blocks[0].reasoning

        tool_calls_list = msg.tool_calls
        if tool_calls_list and msg.role == "ai":
            result_dict["tool_calls"] = [
                {
                    "id": tc.id,
                    "type": "function",
                    "function": {
                        "name": tc.name,
                        "arguments": json.dumps(tc.arguments, ensure_ascii=False),
                    },
                }
                for tc in tool_calls_list
            ]

        return result_dict

    def _format_tools(self, tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
        formatted: list[dict[str, Any]] = []
        for tool in tools:
            if "function" in tool and "type" in tool:
                formatted.append(tool)
            else:
                func_schema: dict[str, Any] = {
                    "name": tool.get("name", ""),
                    "parameters": tool.get("parameters", tool.get("args", {})),
                }
                if tool.get("description"):
                    func_schema["description"] = tool["description"]
                formatted.append({"type": "function", "function": func_schema})
        return formatted

    def _parse_response(self, response: Any) -> LLMResponse:
        choice = response.choices[0] if response.choices else None
        if choice is None:
            return LLMResponse(
                content_blocks=[
                    ErrorBlock(error_type="provider_error", message="No choices in response")
                ]
            )

        message = choice.message
        content_blocks: list[Any] = []

        # DeepSeek reasoning_content
        reasoning_content = getattr(message, "reasoning_content", None)
        if reasoning_content:
            content_blocks.append(ReasoningBlock(reasoning=str(reasoning_content)))

        # Parse content (text)
        content = getattr(message, "content", None)
        if content:
            if isinstance(content, str):
                content_blocks.append(TextBlock(text=content))
            elif isinstance(content, list):
                for part in content:
                    if isinstance(part, dict):
                        if part.get("type") == "text":
                            content_blocks.append(TextBlock(text=part.get("text", "")))
                        elif part.get("type") == "reasoning":
                            content_blocks.append(
                                ReasoningBlock(
                                    reasoning=str(part.get("text", part.get("reasoning", "")))
                                )
                            )

        # Parse tool_calls
        tool_calls = getattr(message, "tool_calls", None)
        if tool_calls:
            for tc in tool_calls:
                arguments: dict[str, Any] = {}
                func = getattr(tc, "function", None)
                if func:
                    args_str = getattr(func, "arguments", "{}")
                    try:
                        arguments = json.loads(args_str) if isinstance(args_str, str) else args_str
                    except json.JSONDecodeError, TypeError:
                        arguments = {}
                    name = getattr(func, "name", "")
                else:
                    arguments = tc.get("arguments", tc.get("args", {}))
                    name = tc.get("name", "")

                content_blocks.append(
                    ToolCallBlock(
                        id=getattr(tc, "id", ""),
                        name=name,
                        arguments=arguments,
                    )
                )

        if not content_blocks and not tool_calls:
            content_blocks.append(TextBlock(text=""))

        # Token usage（归一化口径：prompt_tokens 已含 cached_tokens，cache 维度单列）
        token_usage = None
        usage = getattr(response, "usage", None)
        if usage:
            input_tokens = getattr(usage, "prompt_tokens", 0) or 0
            output_tokens = getattr(usage, "completion_tokens", 0) or 0
            prompt_details = getattr(usage, "prompt_tokens_details", None)
            cached_tokens = getattr(prompt_details, "cached_tokens", 0) if prompt_details else 0
            token_usage = TokenUsage(
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                total_tokens=getattr(usage, "total_tokens", 0) or (input_tokens + output_tokens),
                cache_read_tokens=cached_tokens or 0,
            )

        # Response metadata
        response_metadata: dict[str, Any] = {}
        model_name = getattr(response, "model", None)
        if model_name:
            response_metadata["model"] = model_name
        finish_reason = getattr(choice, "finish_reason", None)
        if finish_reason:
            response_metadata["finish_reason"] = finish_reason
        raw_usage = getattr(response, "usage", None)
        if raw_usage:
            response_metadata["usage"] = {
                "prompt_tokens": getattr(raw_usage, "prompt_tokens", 0),
                "completion_tokens": getattr(raw_usage, "completion_tokens", 0),
                "total_tokens": getattr(raw_usage, "total_tokens", 0),
            }

        return LLMResponse(
            content_blocks=content_blocks,
            token_usage=token_usage,
            response_metadata=response_metadata,
            raw=response,
        )
