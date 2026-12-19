"""导出聊天命令的公开回包。效果证据在传输层单独返回。"""

from typing import get_type_hints

from ghrah_subject.routing.actions import Action
from ghrah_subject.routing.routes import RouteSpec
from pydantic import TypeAdapter


def _schema(model: type) -> dict:
    schema = TypeAdapter(model).json_schema()
    for obj in [schema, *schema.get("$defs", {}).values()]:
        if "properties" not in obj:
            continue
        obj["additionalProperties"] = False
        for name, field in obj["properties"].items():
            if name in {
                "project_id",
                "room_id",
                "agent_id",
                "branch_id",
                "attachment_id",
                "message_id",
                "delivery_id",
                "turn_id",
            }:
                field.update(pattern="^[0-9a-f]{32}$", maxLength=32)
            elif name == "client_request_id":
                field.update(pattern="^[A-Za-z0-9_-]{1,128}$", maxLength=128)
            elif name in {"request_id", "target_turn_id"}:
                field.update(pattern="^[A-Za-z0-9_.-]{1,128}$", maxLength=128)
            elif name == "sequence":
                field.update(pattern="^[0-9]{1,19}$")
    return schema


def chat_handler(route: RouteSpec) -> dict:
    """将单目标、等待种类和输入互斥条件写入协议。"""
    payload = _schema(route.input)
    output = _schema(get_type_hints(route.output)["value"])
    example = {"project_id": "a" * 32, "room_id": "b" * 32}
    errors = {
        "INVALID_ARGUMENT": "请求参数无效。",
        "NOT_FOUND": "目标不存在。",
        "ROOM_READ_ONLY": "当前室或成员不可写。",
        "CORE_UNAVAILABLE": "无法核对 Core 结果，请保留原参数。",
    }
    if route.action == Action.ROOM_CHAT_SEND:
        semantics = "向 Room 的一个成员发送消息，按原请求号和投递地址重放。"
        example.update(agent_id="c" * 32, client_request_id="message-1", text="请概括本次讨论。")
        constraints = [
            "文本与一至八个内容块二选一。仅 targeted 用途需要指定轮次。",
            "原请求不得改变项目、室、成员、显式分支选择或消息内容。",
        ]
        delivery = {
            "delivery_id": "d" * 32,
            "agent_id": example["agent_id"],
            "branch_id": "e" * 32,
            "turn_id": None,
            "sequence": "1",
            "purpose": "task",
            "target_turn_id": None,
            "iteration": None,
            "position": None,
            "error": None,
            "state": "pending",
        }
        output["examples"] = [
            {
                "created": created,
                "message_id": "f" * 32,
                "client_request_id": example["client_request_id"],
                "deliveries": [delivery],
                "branch_head": {"branch_id": delivery["branch_id"], "head_node_id": None},
            }
            for created in (True, False)
        ]
        errors.update(
            TURN_NOT_FOUND="指定补充的轮次不存在。",
            TOO_LARGE="消息超过传输上限。",
            IDEMPOTENCY_CONFLICT="请求号已用于其他目标或内容。",
            ACCESS_DENIED="目标不是室成员。",
            STORAGE_UNAVAILABLE="预留或回执未能保存。",
        )
        retry = "结果不明或保存失败时，用原号和完全相同的参数核对。已确认投递只查证。"
        payload["allOf"] = [
            {
                "if": {"required": ["blocks"], "properties": {"blocks": {"type": "array"}}},
                "then": {
                    "properties": {"text": {"const": ""}, "blocks": {"minItems": 1, "maxItems": 8}}
                },
                "else": {"required": ["text"], "properties": {"text": {"pattern": r"\S"}}},
            },
            {
                "if": {"required": ["purpose"], "properties": {"purpose": {"const": "targeted"}}},
                "then": {
                    "required": ["target_turn_id"],
                    "properties": {"target_turn_id": {"type": "string"}},
                },
                "else": {"properties": {"target_turn_id": {"type": "null"}}},
            },
        ]
        payload["$defs"]["TextBlock"]["properties"]["text"]["pattern"] = r"\S"
    elif route.action == Action.ROOM_HUMAN_INPUT_RESPOND:
        semantics = "向原 Room 成员的指定等待提交答复或操作批准。"
        example.update(agent_id="c" * 32, request_id="ask-1", answers=[{"id": "q", "text": "继续"}])
        constraints = ["ask 接受答案列表或以 null 取消。操作批准提交 approve 和可选原因。"]
        output["examples"] = [
            {"request_id": example["request_id"], "status": status}
            for status in output["properties"]["status"]["enum"]
        ]
        errors["IDEMPOTENCY_CONFLICT"] = "原等待已按其他答案结算。"
        errors["ACCESS_DENIED"] = "未开放答复或成员无权答复。"
        retry = "先核对原等待状态，重试须保持原等待号、种类和答案。"
        payload["if"] = {"properties": {"kind": {"const": "ask"}}}
        payload["then"] = {"properties": {"answers": {"type": ["array", "null"]}}}
        payload["else"] = {"properties": {"answers": {"type": "object"}}}
    elif route.action == Action.ROOM_CHAT_ARCHIVE_HISTORY:
        output["examples"] = [{"changed": True}, {"changed": False}]
        semantics = "推进 Core 中本室的聊天历史归档位置。"
        constraints = ["不改变 Room 目录状态和修订。"]
        retry = "先回读归档位置，确认仍需归档后再提交。"
    else:
        raise ValueError(f"未声明聊天命令 {route.action}")
    constraints.append("浏览器须传项目和室标识。单室句柄可省略路径已提供的标识。")
    return {
        "semantics": semantics,
        "handler": route.handler,
        "kind": "command",
        "input": payload,
        "output": output,
        "example": example,
        "constraints": constraints,
        "errors": errors,
        "retry": retry,
    }
