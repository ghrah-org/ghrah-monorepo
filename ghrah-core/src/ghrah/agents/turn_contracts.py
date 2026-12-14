"""分支领取前的准入类别和模型请求提交前的输入预算。"""

from dataclasses import dataclass
from enum import StrEnum
from typing import Literal, Protocol

from ghrah.ability.records import BoundTool, ToolRef
from ghrah.agents.branch_configuration import ToolMode
from ghrah.agents.turn_state import ModelInput
from pydantic import BaseModel, ConfigDict, Field


class TurnAdmission(StrEnum):
    """区分可共享 Agent 槽位的轮次和需要等待其余槽收束的轮次。"""

    SHARED = "shared"
    EXCLUSIVE = "exclusive"


@dataclass(frozen=True, slots=True)
class ModelCandidate:
    """调度器当前候选投递所选的模型入口。"""

    delivery_id: str
    endpoint: str | None
    tools_override: bool | None = None


@dataclass(frozen=True, slots=True)
class ModelToolSupport:
    """受信模型宿主从候选端点读取的工具能力及固定修订。"""

    candidate: ModelCandidate
    revision: str
    supports_tool_calls: bool = False


class TextOnlyModel(ModelToolSupport):
    """兼容只提供纯文本能力证据的宿主。"""


@dataclass(frozen=True, slots=True)
class BranchAdmission:
    """按分支策略准入，并可携带候选模型的能力证据。"""

    model: ModelToolSupport | None = None


type ToolEffect = Literal["read", "skill", "script", "input", "approval", "effect", "dispatch"]


@dataclass(frozen=True, slots=True)
class ToolTarget:
    """可调用的精确成员及其由 Core 核定的效果类别。"""

    ref: ToolRef
    effect: ToolEffect
    script: str | None = None


class TurnToolPolicy(BaseModel):
    """领取或固定迭代时持久确认的模型声明、目标范围和准入依据。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    mode: ToolMode
    endpoint: str | None
    endpoint_revision: str | None = None
    supports_tool_calls: bool | None = None
    supports_large_reply: bool = False
    payload_fold_bytes: int | None = Field(default=None, ge=1, exclude_if=lambda x: x is None)
    exclusive: bool
    reason: str
    conversation: tuple[ToolRef, ...] = ()
    managed: tuple[BoundTool, ...] = ()
    legacy: tuple[BoundTool, ...] = ()
    direct_targets: tuple[ToolTarget, ...] = ()
    on_demand_targets: tuple[ToolTarget, ...] = ()


@dataclass(frozen=True, slots=True)
class ModelInputBudget:
    """区分实际 IPC 编码字节和模型端点的 Token 预算。"""

    encoded_bytes: int
    ipc_limit_bytes: int | None
    estimated_input_tokens: int | None = None
    context_window_tokens: int | None = None
    reserved_output_tokens: int = 0

    @property
    def fits_ipc(self) -> bool:
        """判断当前编码请求是否能通过受管模型端口。"""
        return self.ipc_limit_bytes is None or self.encoded_bytes <= self.ipc_limit_bytes

    def near_limit(self, percent: int) -> bool:
        """按 IPC 与端点 Token 窗口同时判断是否接近预算。"""
        if (
            self.ipc_limit_bytes is not None
            and self.encoded_bytes * 100 >= self.ipc_limit_bytes * percent
        ):
            return True
        if self.estimated_input_tokens is None or self.context_window_tokens is None:
            return False
        return (
            self.estimated_input_tokens + self.reserved_output_tokens
        ) * 100 >= self.context_window_tokens * percent

    @property
    def fits_model_context(self) -> bool | None:
        """有可靠估算和端点窗口时判断模型是否还有输出空间。"""
        if self.estimated_input_tokens is None or self.context_window_tokens is None:
            return None
        return (
            self.estimated_input_tokens + self.reserved_output_tokens <= self.context_window_tokens
        )


class ModelInputMeasurer(Protocol):
    """由受管模型适配器检查一次已绑定领取的最终请求形状。"""

    def measure_input(
        self, inputs: tuple[ModelInput, ...], tools: tuple[BoundTool, ...], call_id: str
    ) -> ModelInputBudget:
        """以实际请求编码计量，不调用模型或消耗执行权。"""
        ...
