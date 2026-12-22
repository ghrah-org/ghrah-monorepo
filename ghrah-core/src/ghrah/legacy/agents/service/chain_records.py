"""执行链和历史查询共用的不可变节点与事件。"""

from dataclasses import dataclass

from ghrah.legacy.errors import CoreError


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


@dataclass(frozen=True, slots=True)
class AgentEvent:
    """仅采用事件持有新节点，其他事件以基点说明发生位置。"""

    position: int
    event_id: str
    batch_id: str
    version: int
    recorded_at: str
    agent_id: str
    branch_id: str
    source_branch_id: str | None
    kind: str
    cause_id: str | None
    base_node_id: str | None
    node_id: str | None
    delivery_id: str | None
    turn_id: str | None
    instance_id: str | None
    execution_generation: int
    call_id: str | None
    tool_name: str | None
    error_code: str | None


def validate_event_page(after: int, through: int, limit: int) -> None:
    """校验事件页的左开右闭区间与条数，布尔值不能充当位置。"""
    if (
        type(after) is not int
        or type(through) is not int
        or not 0 <= after <= through < 2**63
        or type(limit) is not int
        or not 1 <= limit <= 100
    ):
        raise CoreError("INVALID_ARGUMENT", "执行事件分页范围无效")
