"""从实例绑定成员解析模型工具声明，并固定显式覆盖使用的受管工具别名。"""

from dataclasses import dataclass

from ghrah_core.legacy.ability.access import AbilityAccess
from ghrah_core.legacy.ability.records import BoundTool
from ghrah_core.legacy.agents.entity.branch_configuration import (
    BranchBinding,
)
from ghrah_core.legacy.agents.entity.turn_contracts import (
    ToolTarget,
)


@dataclass(frozen=True, slots=True)
class BranchTool:
    """描述一个工具名及 Core 的声明决定。"""

    binding: BranchBinding
    tool: BoundTool | None
    reason: str | None
    source: str

    def wire(self, abilities: AbilityAccess) -> dict:
        """导出声明资格、定义和独立的执行器状态。"""
        return {
            **self.binding.model_dump(mode="json"),
            "declared": self.tool is not None,
            "reason": self.reason,
            "source": self.source,
            "definition_registered": abilities.catalog.has_member(self.binding.ref),
            "executor_registered": abilities.trusted_managed(self.binding.ref),
        }


@dataclass(frozen=True, slots=True)
class ResolvedTools:
    """从同一授权集合解析的模型声明及可达效果。"""

    rows: tuple[BranchTool, ...]
    managed: tuple[BoundTool, ...]
    legacy: tuple[BoundTool, ...]
    direct_targets: tuple[ToolTarget, ...]
    on_demand_targets: tuple[ToolTarget, ...]
