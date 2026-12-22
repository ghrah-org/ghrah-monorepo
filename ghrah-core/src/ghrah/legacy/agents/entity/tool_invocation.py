"""把账本中的模型调用解析为一个可执行目标及其授权前提。"""

from dataclasses import dataclass

from ghrah.legacy.ability.records import BoundTool, JsonValue, ToolRef
from ghrah.legacy.ability.system_entries import (
    EXECUTE_TOOL,
)


@dataclass(frozen=True, slots=True)
class ManagedInvocation:
    """保留模型外层声明、真实目标与通过校验的宿主参数。"""

    declaration: BoundTool
    ref: ToolRef
    arguments: dict[str, JsonValue]
    skill: ToolRef | None = None
    request_reason: str | None = None

    @property
    def forwarded(self) -> bool:
        """检查是否经按需调用入口转发到另一个 Operation。"""
        return self.declaration.ref == EXECUTE_TOOL
