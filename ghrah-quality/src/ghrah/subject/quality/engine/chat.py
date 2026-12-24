# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""质检引擎与模型之间的轻量对话抽象。

这里只保留 agent loop 真正需要的形状：角色消息、内容块、工具调用与 token 用量。
OpenAI 兼容协议到这些形状的转换由 :mod:`ghrah.subject.quality.engine.openai` 完成；
测试则可以直接注入 :class:`ScriptedLLM` 之类的脚本化实现。
"""

from __future__ import annotations

import json
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any

__all__ = [
    "ChatContentBlock",
    "ChatFormat",
    "ChatMessage",
    "LLMResponse",
    "ReasoningBlock",
    "TextBlock",
    "TokenUsage",
    "ToolCallBlock",
    "ToolResultBlock",
    "extract_token_usage",
]


@dataclass(slots=True)
class TextBlock:
    """文本内容块。"""

    text: str
    type: str = "text"


@dataclass(slots=True)
class ReasoningBlock:
    """模型返回的推理文本块；只用于诊断，不进入用户可见正文。"""

    reasoning: str
    type: str = "reasoning"


@dataclass(slots=True)
class ToolCallBlock:
    """模型发起的一次工具调用；``arguments`` 已是解析后的对象。"""

    id: str
    name: str
    arguments: dict[str, Any] = field(default_factory=dict)
    type: str = "tool_call"


@dataclass(slots=True)
class ToolResultBlock:
    """工具执行结果块，供支持原生 tool 角色的格式回放。"""

    content: str
    tool_call_id: str = ""
    name: str = ""
    success: bool = True
    error: str | None = None
    type: str = "tool_result"


type ChatContentBlock = TextBlock | ReasoningBlock | ToolCallBlock | ToolResultBlock


@dataclass(slots=True)
class TokenUsage:
    """单次模型调用累计的 token 用量。"""

    input_tokens: int = 0
    output_tokens: int = 0


@dataclass(slots=True)
class LLMResponse:
    """一次模型生成的结果。"""

    content_blocks: list[ChatContentBlock] = field(default_factory=list)
    response_metadata: dict[str, Any] | None = None
    usage: TokenUsage | None = None

    @property
    def text(self) -> str:
        """拼接全部文本块；推理块与工具调用不计入正文。"""

        return "".join(block.text for block in self.content_blocks if isinstance(block, TextBlock))

    @property
    def tool_calls(self) -> list[ToolCallBlock]:
        """按出现顺序返回全部工具调用块。"""

        return [block for block in self.content_blocks if isinstance(block, ToolCallBlock)]


@dataclass(slots=True)
class ChatMessage:
    """对话中的一条消息，保留原始内容块以便回放给模型。"""

    role: str
    content_blocks: list[ChatContentBlock] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def system(cls, text: str) -> ChatMessage:
        """构造系统消息。"""

        return cls(role="system", content_blocks=[TextBlock(text=text)])

    @classmethod
    def user(cls, text: str) -> ChatMessage:
        """构造用户消息。"""

        return cls(role="user", content_blocks=[TextBlock(text=text)])

    @classmethod
    def ai(
        cls,
        content_blocks: list[ChatContentBlock] | None = None,
        *,
        metadata: dict[str, Any] | None = None,
    ) -> ChatMessage:
        """构造模型回复消息。"""

        return cls(
            role="ai",
            content_blocks=list(content_blocks or []),
            metadata=dict(metadata or {}),
        )

    @classmethod
    def tool(
        cls,
        call_id: str,
        content: str,
        *,
        name: str = "",
        success: bool = True,
        error: str | None = None,
    ) -> ChatMessage:
        """构造工具结果消息。"""

        return cls(
            role="tool",
            content_blocks=[
                ToolResultBlock(
                    content=content,
                    tool_call_id=call_id,
                    name=name,
                    success=success,
                    error=error,
                )
            ],
            metadata={"call_id": call_id, "name": name, "success": success},
        )


def _as_int(value: Any) -> int:
    """把 token 计数字段安全转成非负整数。"""

    if isinstance(value, bool):
        return 0
    if isinstance(value, int):
        return max(value, 0)
    if isinstance(value, float) and value >= 0:
        return int(value)
    return 0


def extract_token_usage(response: Any) -> TokenUsage | None:
    """从模型响应或原始 usage 映射中提取 token 用量。

    支持本模块的 :class:`LLMResponse`、带 ``usage`` 属性的 SDK 响应，以及
    OpenAI ``prompt_tokens`` / ``completion_tokens`` 与 Responses
    ``input_tokens`` / ``output_tokens`` 两种命名。没有用量信息时返回 ``None``，
    不伪造 0 用量。
    """

    if response is None:
        return None
    if isinstance(response, TokenUsage):
        return response
    usage = getattr(response, "usage", None)
    if usage is None and isinstance(response, dict):
        usage = response.get("usage", response)
    if usage is None:
        return None
    if isinstance(usage, TokenUsage):
        return usage
    if isinstance(usage, dict):
        input_tokens = usage.get("input_tokens", usage.get("prompt_tokens"))
        output_tokens = usage.get("output_tokens", usage.get("completion_tokens"))
        if input_tokens is None and output_tokens is None:
            return None
        return TokenUsage(
            input_tokens=_as_int(input_tokens),
            output_tokens=_as_int(output_tokens),
        )
    input_tokens = getattr(usage, "input_tokens", getattr(usage, "prompt_tokens", None))
    output_tokens = getattr(usage, "output_tokens", getattr(usage, "completion_tokens", None))
    if input_tokens is None and output_tokens is None:
        return None
    return TokenUsage(input_tokens=_as_int(input_tokens), output_tokens=_as_int(output_tokens))


class ChatFormat(ABC):
    """可替换的模型调用格式；引擎只依赖这个接口。"""

    def __init__(self) -> None:
        self._tools: list[dict[str, Any]] = []

    @property
    @abstractmethod
    def model(self) -> str:
        """返回用于报告与元数据的模型名称。"""

    def configure_tools(self, tools: list[dict[str, Any]]) -> None:
        """设置本轮可用的工具 schema（OpenAI function 形状）。"""

        self._tools = [dict(tool) for tool in tools]

    @abstractmethod
    async def generate(
        self,
        messages: list[ChatMessage],
        tools: list[dict[str, Any]] | None = None,
    ) -> LLMResponse:
        """根据当前对话生成下一次模型回复。"""


def loads_tool_arguments(raw: str | None) -> dict[str, Any]:
    """解析工具调用参数字符串；非法 JSON 或非对象时返回空映射。

    非法参数不在这里抛错：调用方会把 ``{}`` 交给工具 schema 校验并得到结构化
    错误，再把错误回灌给模型自行修正。
    """

    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
    except TypeError, ValueError:
        return {}
    return parsed if isinstance(parsed, dict) else {}
