"""分支领取前的准入类别和模型请求提交前的输入预算。"""

from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol

from ghrah.ability.records import BoundTool
from ghrah.agents.branch_configuration import BranchConfiguration
from ghrah.agents.turn_state import ModelInput


class TurnAdmission(StrEnum):
    """区分可共享 Agent 槽位的轮次和需要等待其余槽收束的轮次。"""

    SHARED = "shared"
    EXCLUSIVE = "exclusive"


@dataclass(frozen=True, slots=True)
class ModelCandidate:
    """调度器当前候选轮次所选的模型入口。"""

    turn_id: str
    endpoint: str | None


@dataclass(frozen=True, slots=True)
class TextOnlyModel:
    """受信模型宿主确认的候选端点及其纯文本修订。"""

    candidate: ModelCandidate
    revision: str


@dataclass(frozen=True, slots=True)
class BranchAdmission:
    """用同一个分支工具解析器判定领取和调度状态。"""

    has_tools: Callable[[str, BranchConfiguration], bool]
    text_only_model: TextOnlyModel | None = None


@dataclass(frozen=True, slots=True)
class ModelInputBudget:
    """区分实际 IPC 编码字节和模型端点的 Token 预算。"""

    encoded_bytes: int
    ipc_limit_bytes: int
    estimated_input_tokens: int | None = None
    context_window_tokens: int | None = None
    reserved_output_tokens: int = 0

    @property
    def fits_ipc(self) -> bool:
        """判断当前编码请求是否能通过受管模型端口。"""
        return self.encoded_bytes <= self.ipc_limit_bytes

    def near_limit(self, percent: int) -> bool:
        """按 IPC 与端点 Token 窗口同时判断是否接近预算。"""
        if self.encoded_bytes * 100 >= self.ipc_limit_bytes * percent:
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
