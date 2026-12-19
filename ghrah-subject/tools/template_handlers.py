"""从两个入口共享的真实门面生成展开后的查询协议。"""

from typing import Literal

from ghrah_subject.routing.actions import Action
from ghrah_subject.routing.dispatch import index_routes
from ghrah_subject.routing.routes import ROUTES
from pydantic import TypeAdapter

_NOTES = {
    Action.LIST: "按模板身份升序、修订降序返回摘要，默认只列未归档的当前修订。",
    Action.GET: "返回完整配置。指定修订不存在时返回错误，省略修订时取当前版本。",
    Action.REVISIONS: "按修订降序列出该模板的历史摘要，包含归档记录。",
    Action.MEMBERS: "只读保存的成员快照，不查询在线目录。",
    Action.ENDPOINTS: "按名称列出可选模型端点，不返回连接参数。",
    Action.MEMBER_OPTIONS: "按能力包分页。候选成员不代表已获授权。",
}


def _schema(model: type, mode: Literal["validation", "serialization"]) -> dict:
    schema = TypeAdapter(model).json_schema(mode=mode)
    definitions = schema.get("$defs", {})
    if "JsonObject" in definitions:
        # 两个兼容扩展在传输时恢复为原 JSON 对象。
        definitions["JsonObject"] = {"type": "object", "additionalProperties": True}
    for obj in (schema, *definitions.values()):
        if "properties" not in obj:
            continue
        obj["additionalProperties"] = False
        for name, field in obj["properties"].items():
            for variant in field.get("anyOf", [field]):
                if name == "template_id" and variant.get("type") == "string":
                    variant.update(pattern="^[0-9a-f]{32}$", maxLength=32)
                if name == "revision" and variant.get("type") == "integer":
                    variant.update(minimum=1, maximum=2**53 - 1)
    return schema


def handlers() -> dict[str, dict]:
    """显式展开请求类型，避免反射把整个请求包在 request 字段内。"""
    result = {}
    for name, route in index_routes(ROUTES).items():
        inputs = _schema(route.input, "validation")
        example = {}
        errors = {"INVALID_ARGUMENT": "查询参数无效。", "ACCESS_DENIED": "没有读取权限。"}
        constraints = ["主体与资源由句柄确定。"]
        if "template_id" in inputs.get("required", []):
            example["template_id"] = "0123456789abcdef0123456789abcdef"
            errors["NOT_FOUND"] = "模板或修订不存在。"
        if "cursor" in inputs["properties"]:
            constraints.append("首次省略 cursor，后续使用上页的 next_cursor，直到其为 null。")
        if route.action in (Action.ENDPOINTS, Action.MEMBER_OPTIONS):
            errors["PROVIDER_UNAVAILABLE"] = "目录暂不可用。"
            errors["MIGRATION_REQUIRED"] = "目录存储需要迁移。"
        else:
            errors["STORAGE_UNAVAILABLE"] = "模板存储不可用。"
        if route.action in (Action.LIST, Action.REVISIONS):
            errors["RECORD_TOO_LARGE"] = "模板摘要过大。"
        result[name] = {
            "handler": route.handler,
            "input": inputs,
            "output": _schema(route.output, "serialization"),
            "kind": "query",
            "semantics": _NOTES[route.action],
            "constraints": constraints,
            "example": example,
            "errors": errors,
            "retry": "可以重新读取，结果反映查询时的状态。",
        }
    return result
