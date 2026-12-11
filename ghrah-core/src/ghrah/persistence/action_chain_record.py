"""持久化的 ActionChain 节点记录。"""

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class ActionNode:
    """单个持久执行节点，正文与回复沿轮次引用读取。"""

    sequence: int
    node_id: str
    session_id: str
    branch_id: str
    parent_node_id: str | None
    turn_id: str | None
    instance_id: str | None
    kind: str
    recorded_at: str
    call_id: str | None
    tool_name: str | None
    error_code: str | None
    execution_generation: int
