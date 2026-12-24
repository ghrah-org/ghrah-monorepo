# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""演化域使用的最小对话格式协议，不依赖旧宿主包。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True, slots=True)
class TextBlock:
    """模型回复中的一段纯文本。"""

    text: str


@dataclass(frozen=True, slots=True)
class ChatMessage:
    """一条 system、user 或 assistant 消息。"""

    role: str
    content_blocks: list[Any] = field(default_factory=list)

    @classmethod
    def system(cls, text: str) -> ChatMessage:
        """创建 system 消息。"""
        return cls("system", [TextBlock(text)])

    @classmethod
    def user(cls, text: str) -> ChatMessage:
        """创建 user 消息。"""
        return cls("user", [TextBlock(text)])

    @property
    def text(self) -> str:
        """拼接所有文本块。"""
        return "".join(str(getattr(block, "text", "")) for block in self.content_blocks)


@dataclass(frozen=True, slots=True)
class LLMResponse:
    """异步对话格式的纯文本回复。"""

    content_blocks: list[Any] = field(default_factory=list)
    model: str = ""

    @property
    def text(self) -> str:
        """拼接回复中的全部文本。"""
        return "".join(str(getattr(block, "text", "")) for block in self.content_blocks)


class ChatFormat:
    """由宿主模型执行器实现的一次非流式对话调用。"""

    @property
    def model(self) -> str:
        """返回实际调用的模型名。"""
        return ""

    async def generate(
        self, messages: list[ChatMessage], tools: list[Any] | None = None
    ) -> LLMResponse:
        """执行一次对话；参数工具列表只保留旧调用签名。"""
        raise NotImplementedError


__all__ = ["ChatFormat", "ChatMessage", "LLMResponse", "TextBlock"]
