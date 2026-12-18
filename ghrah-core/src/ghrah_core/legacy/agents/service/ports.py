"""回合执行依赖的模型端口协议。"""

from typing import Protocol

from ghrah_core.legacy.ability.records import BoundTool
from ghrah_core.legacy.agents.entity.model_usage import MeteredReply
from ghrah_core.legacy.agents.entity.turn_state import (
    ModelInput,
    ToolCall,
)


class ToolModel(Protocol):
    """宿主注入的结构化模型端口。

    项目运行中实际注入的是 ``ProjectTextModel``。必需成员只有
    ``supports_conversation`` 与 ``step``；执行器还会按需检查以下可选能力：

    - ``managed_tool_calls=True``：走受管工具通道，``_model_step`` 优先调用
      ``step_for_turn(inputs, tools, call_id)``，返回 ``MeteredReply``。
    - ``step_for_turn``：形如
      ``(tuple[Message | ToolCall | ToolResult, ...], tuple[BoundTool, ...], str)
      -> Awaitable[MeteredReply]``；``tools`` 是当前模型声明，``call_id`` 是写账本的调用号。
    - ``prepare(endpoint_revision)``：请求前探测模型端点并返回核验后的修订号。
    - ``supports_tool_calls`` / ``supports_large_reply``：端点能力，由 ``prepare`` 写入。
    """

    supports_conversation: bool

    async def step(
        self, inputs: tuple[ModelInput, ...], tools: tuple[BoundTool, ...]
    ) -> str | ToolCall | MeteredReply:
        """兼容入口：返回文本、单个工具调用或带计量的模型回执。"""
        ...
