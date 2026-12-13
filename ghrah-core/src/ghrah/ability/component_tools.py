"""兼容既有组件执行器导入。路由与生命周期统一归 AbilityRegistry。"""

from ghrah.ability.declarations import ComponentAbility
from ghrah.ability.host import ComponentExecute, ComponentPlan
from ghrah.ability.registry import AbilityRegistry as ComponentTools
from ghrah.ability.registry import ExecutorInstance

__all__ = [
    "ComponentAbility",
    "ComponentExecute",
    "ComponentPlan",
    "ComponentTools",
    "ExecutorInstance",
]
