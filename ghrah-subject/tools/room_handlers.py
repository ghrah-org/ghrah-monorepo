"""只为已绑定门面的 Room 动作生成公开协议。"""

from typing import Literal, get_type_hints

from ghrah_subject.bootstrap.declarations import ROOM_ACTIONS
from ghrah_subject.entity.common import CommandResult
from ghrah_subject.routing.dispatch import index_routes
from ghrah_subject.routing.routes import ROUTES
from pydantic import TypeAdapter


def _schema(model: type, mode: Literal["validation", "serialization"]) -> dict:
    schema = TypeAdapter(model).json_schema(mode=mode)
    for obj in [schema, *schema.get("$defs", {}).values()]:
        if "properties" not in obj:
            continue
        fields = obj["properties"]
        if internal := fields.keys() & {"principal", "ctx", "changed", "allowed_actions"}:
            raise ValueError(f"Room 协议含内部字段 {sorted(internal)}")
        obj["additionalProperties"] = False
    return schema


def handlers() -> dict[str, dict]:
    """从显式路由读取一对输入输出类型，写入只导出业务值。"""
    result = {}
    for name, route in index_routes(ROUTES).items():
        if name not in ROOM_ACTIONS:
            continue
        command = issubclass(route.output, CommandResult)
        output = get_type_hints(route.output)["value"] if command else route.output
        result[name] = {
            "handler": route.handler,
            "input": _schema(route.input, "validation"),
            "output": _schema(output, "serialization"),
            "kind": "command" if command else "query",
        }
    return result
