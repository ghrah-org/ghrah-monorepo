"""主动申请的模型视图和宿主执行前裁定。"""

from ghrah.legacy.ability.records import JsonValue
from ghrah.legacy.errors import CoreError
from ghrah.legacy.validation import identifier, text_value

MAX_REASON = 512
OPERATION_REQUEST = "operation_request"


def request_schema(schema: dict) -> dict:
    """仅在模型看到的目标参数中增加申请理由，保留原始业务契约。"""
    return {
        **schema,
        "properties": {
            **schema.get("properties", {}),
            "request_reason": {
                "type": "string",
                "minLength": 1,
                "maxLength": MAX_REASON,
                "description": "Optional. To request confirmation for this execution if needed, "
                "explain the reason to the user in their language. Omit for an ordinary call.",
            },
        },
    }


def separate_reason(arguments: dict[str, JsonValue]) -> tuple[dict[str, JsonValue], str | None]:
    """从已声明支持申请的调用里分离控制信息，原始账本参数保持不变。"""
    if "request_reason" not in arguments:
        return arguments, None
    business = arguments.copy()
    reason = business.pop("request_reason")
    if not isinstance(reason, str) or not reason.strip() or len(reason) > MAX_REASON:
        raise CoreError("INVALID_TOOL_ARGUMENTS", "申请理由须为非空且长度受限的文本")
    return business, reason.strip()


def check_ruling(result: dict, *, generic: bool = False) -> dict:
    """校验无效果的裁定，禁止含混答复进入等待或直接执行。"""
    try:
        if result.get("decision") == "ALLOW" and result.keys() == {"decision", "plan_id"}:
            identifier(result["plan_id"], "计划标识")
            return result
        if result.get("decision") == "DENY" and type(result.get("requestable")) is bool:
            text_value(result.get("reason"), "拒绝原因", max_length=MAX_REASON)
            keys = {"decision", "reason", "requestable"}
            if result["requestable"]:
                keys.add("plan")
                plan = result.get("plan")
                if not isinstance(plan, dict) or {"reason", "request_reason"} & plan.keys():
                    raise CoreError("INVALID_TOOL_OUTPUT", "申请计划无效")
                identifier(plan.get("plan_id"), "计划标识")
                if generic:
                    if plan.keys() != {"plan_id", "target", "impact"}:
                        raise CoreError("INVALID_TOOL_OUTPUT", "通用申请计划字段无效")
                    for key in ("target", "impact"):
                        text_value(plan[key], "申请计划说明", max_length=MAX_REASON)
            if result.keys() == keys:
                return result
    except CoreError as exc:
        raise CoreError("INVALID_TOOL_OUTPUT", "宿主裁定无效") from exc
    raise CoreError("INVALID_TOOL_OUTPUT", "宿主裁定无效")
