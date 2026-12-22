"""受管工具的持久审批与一次性执行前提。"""

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class ApprovedPlan:
    """Core 从原调用的持久批准取得的计划及期限。"""

    plan_id: str
    expires_at: int


@dataclass(frozen=True, slots=True)
class DirectPlan:
    """宿主允许直接执行的计划，仅用于执行前复核，不携带人工批准。"""

    plan_id: str


type ExecutionPlan = ApprovedPlan | DirectPlan
