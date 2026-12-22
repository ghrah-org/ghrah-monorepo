"""受管工具的持久审批与一次性执行前提。"""

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class ApprovedPlan:
    """Core 从原调用的持久批准取得的计划及期限。"""

    plan_id: str
    expires_at: int
