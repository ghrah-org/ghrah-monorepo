"""只为已绑定门面的 Room 动作生成公开协议。"""

from typing import Literal, get_type_hints

from ghrah_subject.bootstrap.declarations import ROOM_ACTIONS
from ghrah_subject.entity.common import CommandResult
from ghrah_subject.entity.paging import PAGE_BYTES, PAGE_SIZE
from ghrah_subject.entity.room_directory import PREVIEW_SIZE
from ghrah_subject.routing.actions import Action
from ghrah_subject.routing.dispatch import index_routes
from ghrah_subject.routing.routes import ROUTES
from pydantic import TypeAdapter

_ID = {"pattern": "^[0-9a-f]{32}$", "maxLength": 32}
_SEMANTICS = {
    Action.ROOM_LIST: "按 Room ID 升序列出项目下的室，默认隐藏已归档室。",
    Action.ROOM_GET: "按项目与 Room 的组合身份读取详情，已归档室仍可读取。",
    Action.ROOM_MEMBER_LIST: "按 Agent ID 升序读取成员。默认只含活动关系，"
    "include_removed 才含退出关系。"
    "归档 Agent 可见，删除中及已删除 Agent 始终排除。",
}


def _schema(model: type, mode: Literal["validation", "serialization"]) -> dict:
    schema = TypeAdapter(model).json_schema(mode=mode)
    for obj in [schema, *schema.get("$defs", {}).values()]:
        if "properties" not in obj:
            continue
        fields = obj["properties"]
        if internal := fields.keys() & {"principal", "ctx", "changed", "allowed_actions"}:
            raise ValueError(f"Room 协议含内部字段 {sorted(internal)}")
        obj["additionalProperties"] = False
        for name, field in fields.items():
            if name in {"project_id", "room_id", "agent_id", "default_branch_id"}:
                field.update(_ID)
            elif name in {"cursor", "next_cursor"}:
                field["anyOf"][0].update(_ID)
            elif name == "limit":
                field.update(minimum=1, maximum=PAGE_SIZE)
            elif name == "member_summary":
                fields[name] = field["anyOf"][0]
            elif name in {"revision", "count"}:
                field["minimum"] = 0
            elif name == "preview":
                field["maxItems"] = PREVIEW_SIZE
            elif name == "items":
                field["maxItems"] = PAGE_SIZE
    return schema


def handlers() -> dict[str, dict]:
    """从显式路由读取一对输入输出类型，写入只导出业务值。"""
    result = {}
    for name, route in index_routes(ROUTES).items():
        if name not in ROOM_ACTIONS:
            continue
        command = issubclass(route.output, CommandResult)
        output = get_type_hints(route.output)["value"] if command else route.output
        example = {"project_id": "a" * 32}
        errors = {
            "INVALID_ARGUMENT": "标识、筛选条件或分页参数无效。",
            "NOT_FOUND": "项目或指定 Room 不存在。",
            "ACCESS_DENIED": "资源或动作未获授权。",
            "STORAGE_UNAVAILABLE": "存储读取失败。",
        }
        path = "/projects/{project_id}/rooms"
        if route.action != Action.ROOM_LIST:
            path += "/{room_id}"
            example["room_id"] = "b" * 32
        constraints = [f"浏览器提供完整标识。使用 {path} 句柄可省略路径中的标识，同名字段须一致。"]
        if route.action != Action.ROOM_GET:
            example["limit"] = 10
            constraints.append(
                f"每页条目合计最多 {PAGE_BYTES} 字节。按 next_cursor 续页，直到为 null。"
            )
            errors["RECORD_TOO_LARGE"] = "单条记录超过分页预算。"
        if route.action != Action.ROOM_MEMBER_LIST:
            example["include_member_summary"] = True
            constraints.append(
                "仅按需附带成员摘要，统计当前未进入删除流程的活动关系，"
                f"按 Agent ID 最多预览 {PREVIEW_SIZE} 人。"
            )
        result[name] = {
            "semantics": _SEMANTICS[route.action],
            "example": example,
            "constraints": constraints,
            "errors": errors,
            "retry": "可使用相同参数重新查询。",
            "handler": route.handler,
            "input": _schema(route.input, "validation"),
            "output": _schema(output, "serialization"),
            "kind": "command" if command else "query",
        }
    return result
