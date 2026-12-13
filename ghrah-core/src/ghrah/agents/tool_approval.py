"""受管工具的持久审批与一次性执行前提。"""

from dataclasses import dataclass
from time import time

from ghrah.ability.records import JsonValue
from ghrah.errors import CoreError
from ghrah.validation import text_value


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


def approval_answer(_prompt: dict, response: object) -> JsonValue:
    """核验来自 Room 操作者的结构化决定。"""
    if (
        not isinstance(response, dict)
        or response.keys() - {"approve", "reason"}
        or type(response.get("approve")) is not bool
    ):
        raise CoreError("INVALID_ARGUMENT", "请提交明确的批准或拒绝")
    if "reason" in response:
        text_value(response["reason"], "审批说明", max_length=320)
    return response


def approved_plan(decision: dict | None) -> ApprovedPlan:
    """读取仍有效的原调用批准及其冻结计划。"""
    if decision is None:
        raise CoreError("APPROVAL_REQUIRED", "原调用还没有持久审批")
    if decision["status"] == "expired":
        raise CoreError("APPROVAL_EXPIRED", "审批已经到期")
    if decision["status"] != "responded" or decision["response"]["approve"] is not True:
        raise CoreError("APPROVAL_DENIED", "原工具调用未获批准")
    expires_at = decision["expires_at"]
    if expires_at <= time():
        raise CoreError("APPROVAL_EXPIRED", "审批已经到期")
    return ApprovedPlan(decision["prompt"]["plan_id"], expires_at)
