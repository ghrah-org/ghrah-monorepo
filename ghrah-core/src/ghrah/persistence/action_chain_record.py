"""持久化的 ActionChain 节点记录。"""

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class ActionNode:
    """不可变的状态变化，事件标识关联采用依据及原始内容。"""

    sequence: int
    node_id: str
    agent_id: str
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
    event_id: str
