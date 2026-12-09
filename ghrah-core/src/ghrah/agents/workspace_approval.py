"""Workspace 工具的审批类型与一次性执行前提。"""

from time import time

from ghrah.ability.records import JsonValue, ToolRef
from ghrah.errors import CoreError
from ghrah.validation import text_value

WORKSPACE_WRITE = ToolRef("ghrah.fs", "0.1.0", "write_file")
WORKSPACE_WRITE_KIND = "workspace_write"
WORKSPACE_SHELL = ToolRef("ghrah.shell", "0.1.0", "execute_command")
WORKSPACE_SHELL_KIND = "workspace_shell"
APPROVAL_KINDS = {WORKSPACE_WRITE: WORKSPACE_WRITE_KIND, WORKSPACE_SHELL: WORKSPACE_SHELL_KIND}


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


def approved_plan(decision: dict | None) -> tuple[str, int]:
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
    return decision["prompt"]["plan_id"], expires_at
