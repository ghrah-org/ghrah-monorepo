"""受管模型端口与 Chat Completions 共用的结构化工具编码。"""

from typing import TypedDict

from ghrah_core.legacy.ability.records import (
    JsonValue,
)


class ToolDefinition(TypedDict):
    """受管工作进程可见的工具声明。"""

    name: str
    description: str
    parameters: dict[str, JsonValue]
