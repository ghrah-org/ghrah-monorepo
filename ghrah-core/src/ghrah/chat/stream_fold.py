# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""把 LLMStreamEvent 折成可见正文与终态响应。

终态事件若已带完整 ``LLMResponse``，以它为准。没有终态对象时，用增量拼出与
非流式解析相同的文本、推理和工具参数。折叠结果不是对话事实：调用方只在拿到
终态响应后才写入消息历史。
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from contextlib import aclosing
from dataclasses import dataclass, field
from typing import Any

from ghrah.chat.content import ReasoningBlock, TextBlock, ToolCallBlock, ToolCallChunkBlock
from ghrah.chat.format import LLMResponse, LLMStreamEvent

# 预览快照的合并阈值：满一段可见文本，或距上一帧已过一段时间，才发一帧全文。
PREVIEW_INTERVAL_S = 0.08
PREVIEW_CHARS = 80


@dataclass
class _ToolSlot:
    index: int
    id: str = ""
    name: str = ""
    arguments: str = ""


@dataclass
class StreamFold:
    """按到达顺序折叠流事件。"""

    text: str = ""
    reasoning: str = ""
    tools: dict[int, _ToolSlot] = field(default_factory=dict)
    response: LLMResponse | None = None

    def add(self, event: LLMStreamEvent) -> None:
        """吃进一条增量或终态。终态响应覆盖此前用碎片拼出的结果。"""
        if event.response is not None:
            self.response = event.response
        block = event.block
        if isinstance(block, TextBlock):
            self.text += block.text
        elif isinstance(block, ReasoningBlock):
            self.reasoning += block.reasoning
        elif isinstance(block, ToolCallChunkBlock):
            slot = self.tools.get(block.index)
            if slot is None:
                slot = _ToolSlot(index=block.index)
                self.tools[block.index] = slot
            if block.id:
                slot.id = block.id
            if block.name:
                slot.name += block.name
            if block.arguments_chunk:
                slot.arguments += block.arguments_chunk

    @property
    def visible_text(self) -> str:
        """当前可投影给用户的正文。终态响应优先于碎片拼接。"""
        if self.response is not None:
            return self.response.text
        return self.text

    @property
    def visible_reasoning(self) -> str:
        """模型实际返回的推理内容；与最终回答正文分开投影。"""
        if self.response is not None:
            return "".join(
                block.reasoning
                for block in self.response.content_blocks
                if isinstance(block, ReasoningBlock)
            )
        return self.reasoning

    def finish(self) -> LLMResponse:
        """返回终态响应。没有终态对象时，按非流式解析的块顺序拼一份。"""
        if self.response is not None:
            return self.response
        blocks: list[Any] = []
        if self.reasoning:
            blocks.append(ReasoningBlock(reasoning=self.reasoning))
        if self.text:
            blocks.append(TextBlock(text=self.text))
        for index in sorted(self.tools):
            slot = self.tools[index]
            raw = slot.arguments or "{}"
            try:
                arguments = json.loads(raw) if isinstance(raw, str) else raw
                if not isinstance(arguments, dict):
                    arguments = {}
            except json.JSONDecodeError, TypeError:
                arguments = {}
            blocks.append(ToolCallBlock(id=slot.id, name=slot.name, arguments=arguments))
        if not blocks:
            blocks.append(TextBlock(text=""))
        return LLMResponse(content_blocks=blocks)


async def iter_llm_events(
    llm: Any,
    messages: list[Any],
    tools: list[dict[str, Any]] | None = None,
) -> AsyncIterator[LLMStreamEvent]:
    """消费原生流；适配器没有 ``stream`` 或明确拒绝时，退回一次 ``generate()``。

    已经产出增量后再遇到 ``NotImplementedError`` 不再退回，避免对同一请求打两次模型。
    """
    stream_fn = getattr(type(llm), "stream", None)
    if not callable(stream_fn):
        response = await _call_llm(llm.generate, messages, tools)
        yield LLMStreamEvent(response=response)
        return

    yielded = False
    try:
        async with aclosing(_call_llm(llm.stream, messages, tools)) as events:
            async for event in events:
                yielded = True
                yield event
    except NotImplementedError:
        if yielded:
            raise
    else:
        return

    response = await _call_llm(llm.generate, messages, tools)
    yield LLMStreamEvent(response=response)


def _call_llm(method: Any, messages: list[Any], tools: list[dict[str, Any]] | None) -> Any:
    """没有工具列表时保持原来的单参数调用，避免改掉现有替身的签名。"""
    if tools is None:
        return method(messages)
    return method(messages, tools)


__all__ = ["PREVIEW_CHARS", "PREVIEW_INTERVAL_S", "StreamFold", "iter_llm_events"]
