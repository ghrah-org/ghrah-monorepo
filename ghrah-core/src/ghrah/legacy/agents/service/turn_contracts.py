"""分支领取前的准入类别和模型请求提交前的输入预算。"""

from typing import Protocol

from ghrah.legacy.ability.records import BoundTool
from ghrah.legacy.agents.entity.turn_contracts import (
    ModelInputBudget,
)
from ghrah.legacy.agents.entity.turn_state import ModelInput


class ModelInputMeasurer(Protocol):
    """由受管模型适配器检查一次已绑定领取的最终请求形状。"""

    def measure_input(
        self, inputs: tuple[ModelInput, ...], tools: tuple[BoundTool, ...], call_id: str
    ) -> ModelInputBudget:
        """以实际请求编码计量，不调用模型或消耗执行权。"""
        ...
