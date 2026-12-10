# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""流事件折叠与「没有原生流就退回 generate」的契约。"""

from __future__ import annotations

from typing import Any

import pytest

from ghrah.chat.content import ReasoningBlock, TextBlock, ToolCallBlock, ToolCallChunkBlock
from ghrah.chat.format import LLMResponse, LLMStreamEvent
from ghrah.chat.stream_fold import StreamFold, iter_llm_events


def test_terminal_response_is_kept_instead_of_reparsing_chunks() -> None:
    terminal = LLMResponse(
        content_blocks=[
            TextBlock(text="full"),
            ToolCallBlock(id="call-1", name="read", arguments={"path": "x"}),
        ]
    )
    fold = StreamFold()
    fold.add(LLMStreamEvent(block=TextBlock(text="fu")))
    fold.add(LLMStreamEvent(block=TextBlock(text="ll-chunk")))
    fold.add(LLMStreamEvent(response=terminal))

    assert fold.finish() is terminal
    assert fold.visible_text == "full"


def test_delta_only_fold_matches_nonstream_block_order() -> None:
    fold = StreamFold()
    fold.add(LLMStreamEvent(block=ReasoningBlock(reasoning="think")))
    fold.add(LLMStreamEvent(block=TextBlock(text="Hello")))
    fold.add(
        LLMStreamEvent(
            block=ToolCallChunkBlock(index=0, id="old", name="re", arguments_chunk='{"path":')
        )
    )
    fold.add(
        LLMStreamEvent(
            block=ToolCallChunkBlock(index=0, id="c1", name="ad", arguments_chunk='"/tmp"}')
        )
    )
    fold.add(
        LLMStreamEvent(
            block=ToolCallChunkBlock(index=1, id="c2", name="search", arguments_chunk="[1]")
        )
    )

    result = fold.finish()

    assert result.reasoning == "think"
    assert result.text == "Hello"
    assert [(call.id, call.name, call.arguments) for call in result.tool_calls] == [
        ("c1", "read", {"path": "/tmp"}),
        ("c2", "search", {}),
    ]


class _GenerateOnly:
    def __init__(self, response: LLMResponse) -> None:
        self.response = response
        self.generate_calls = 0

    async def generate(
        self, messages: list[Any], tools: list[dict[str, Any]] | None = None
    ) -> LLMResponse:
        self.generate_calls += 1
        return self.response


class _NoNativeStream(_GenerateOnly):
    async def stream(self, messages: list[Any], tools: list[dict[str, Any]] | None = None) -> Any:
        raise NotImplementedError("native stream is unavailable")
        yield


class _PartialThenUnavailable:
    def __init__(self) -> None:
        self.generate_calls = 0

    async def stream(self, messages: list[Any], tools: list[dict[str, Any]] | None = None) -> Any:
        yield LLMStreamEvent(block=TextBlock(text="partial"))
        raise NotImplementedError("too late")

    async def generate(
        self, messages: list[Any], tools: list[dict[str, Any]] | None = None
    ) -> LLMResponse:
        self.generate_calls += 1
        return LLMResponse(content_blocks=[TextBlock(text="should not be used")])


async def test_missing_stream_falls_back_to_one_generate() -> None:
    response = LLMResponse(content_blocks=[TextBlock(text="whole")])
    llm = _GenerateOnly(response)

    events = [event async for event in iter_llm_events(llm, [])]

    assert events == [LLMStreamEvent(response=response)]
    assert llm.generate_calls == 1


async def test_not_implemented_before_any_delta_falls_back_to_generate() -> None:
    response = LLMResponse(content_blocks=[TextBlock(text="whole")])
    llm = _NoNativeStream(response)

    events = [event async for event in iter_llm_events(llm, [])]

    assert events == [LLMStreamEvent(response=response)]
    assert llm.generate_calls == 1


async def test_not_implemented_after_a_delta_does_not_call_generate() -> None:
    llm = _PartialThenUnavailable()

    with pytest.raises(NotImplementedError):
        _ = [event async for event in iter_llm_events(llm, [])]

    assert llm.generate_calls == 0
