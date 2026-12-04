# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""ChatFormat → 同步 Completion 的适配测试。"""

from __future__ import annotations

import asyncio

import pytest
from ghrah.chat.content import TextBlock
from ghrah.chat.format import ChatFormat, LLMResponse
from ghrah.chat.message import ChatMessage

from ghrah.subject.evolution.core import ChatFormatCompletion, GoalJudgeError


class _FakeFormat(ChatFormat):
    def __init__(self, text: str = "ok") -> None:
        super().__init__()
        self.text = text
        self.messages: list[ChatMessage] = []

    @property
    def model(self) -> str:
        return "fake-model"

    async def generate(self, messages, tools=None):
        self.messages = messages
        return LLMResponse(content_blocks=[TextBlock(text=self.text)])


def test_chat_format_completion_sends_system_and_user() -> None:
    fmt = _FakeFormat("hello")
    completion = ChatFormatCompletion(fmt)
    assert completion.complete("system prompt", "user prompt") == "hello"
    assert [message.role for message in fmt.messages] == ["system", "user"]
    assert fmt.messages[0].text == "system prompt"
    assert fmt.messages[1].text == "user prompt"


def test_empty_response_is_error() -> None:
    with pytest.raises(GoalJudgeError):
        ChatFormatCompletion(_FakeFormat("   ")).complete("s", "u")


def test_reuses_event_loop_across_calls() -> None:
    class _LoopFormat(_FakeFormat):
        def __init__(self) -> None:
            super().__init__("ok")
            self.loops: list[asyncio.AbstractEventLoop] = []

        async def generate(self, messages, tools=None):
            self.loops.append(asyncio.get_running_loop())
            return LLMResponse(content_blocks=[TextBlock(text=self.text)])

    fmt = _LoopFormat()
    completion = ChatFormatCompletion(fmt)
    assert completion.complete("s", "u1") == "ok"
    assert completion.complete("s", "u2") == "ok"
    assert len(fmt.loops) == 2
    assert fmt.loops[0] is fmt.loops[1]
    assert not fmt.loops[0].is_closed()
