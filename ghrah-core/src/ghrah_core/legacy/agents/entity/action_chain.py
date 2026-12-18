"""读取 Agent 的分支，并记录当前受管轮次的执行节点。"""

from dataclasses import dataclass

from ghrah_core.legacy.persistence.action_chain_nodes import ActionNode as ActionNode
from ghrah_core.legacy.persistence.action_chain_nodes import StepKind as StepKind


@dataclass(frozen=True, slots=True)
class ActionBranch:
    """Agent 下有稳定身份和最新节点引用的分支。"""

    branch_id: str
    agent_id: str
    name: str
    head_node_id: str | None
    archived: bool
    is_main: bool
