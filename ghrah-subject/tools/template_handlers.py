"""从两个入口共享的真实门面生成展开后的动作协议。"""

from typing import Literal, get_type_hints

from ghrah_subject.entity.template_config import TemplateWrite
from ghrah_subject.routing.actions import Action
from ghrah_subject.routing.dispatch import index_routes
from ghrah_subject.routing.routes import ROUTES
from ghrah_subject.template_protocol import ACTIONS
from pydantic import TypeAdapter

_NOTES = {
    Action.CREATE: "在当前实例创建修订 1，命名空间和名称在归档后仍被保留。返回首次创建详情。",
    Action.UPDATE: "仅允许修改未归档的最新修订。每次有效更新都会新增修订，保留最初的创建时间。",
    Action.ARCHIVE: "归档全部修订，返回最新详情。匹配修订重复归档不再写入。",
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
    if mode == "validation" and "Member" in definitions:
        # 只有历史内核成员可省略版本或显式传 null。
        member = definitions["Member"]
        member["required"].remove("version")
        member["properties"]["version"]["type"] = ["string", "null"]
        member["if"] = {
            "required": ["ability_type"],
            "properties": {"ability_type": {"const": "kernel"}},
        }
        member["else"] = {
            "required": ["version"],
            "properties": {"version": {"type": "string"}},
        }
    if "UpdateConfig" in definitions:
        patch = definitions["UpdateConfig"]
        patch["anyOf"] = [
            {"required": [field], "properties": {field: {"not": {"type": "null"}}}}
            for field in patch["properties"]
        ]
    for obj in (schema, *definitions.values()):
        if "properties" not in obj:
            continue
        if mode == "serialization":
            obj["required"] = list(obj["properties"])
            for field in obj["properties"].values():
                field.pop("default", None)
            # 保持原有查询输出的字段顺序。
            for key in ("title", "type"):
                obj[key] = obj.pop(key)
        obj["additionalProperties"] = False
        for name, field in obj["properties"].items():
            for variant in field.get("anyOf", [field]):
                if name == "template_id" and variant.get("type") == "string":
                    variant.update(pattern="^[0-9a-f]{32}$", maxLength=32)
                if name == "request_id":
                    variant.update(pattern="^[A-Za-z0-9_-]{1,128}$", maxLength=128)
                if name == "expected_revision":
                    variant.update(minimum=0)
                if name == "revision" and variant.get("type") == "integer":
                    variant.update(minimum=1, maximum=2**53 - 1)
    return schema


def handlers() -> dict[str, dict]:
    """显式展开请求类型，避免反射把整个请求包在 request 字段内。"""
    result = {}
    for name, route in index_routes(ROUTES).items():
        if name not in ACTIONS:
            continue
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
        command = issubclass(route.output, TemplateWrite)
        output = get_type_hints(route.output)["value"] if command else route.output
        if command:
            errors["ACCESS_DENIED"] = "没有该模板动作的许可。"
            errors["STORAGE_UNAVAILABLE"] = "存储操作失败，请核对提交结果。"
            errors["INVALID_ARGUMENT"] = "模板身份、配置、修订或请求号无效。"
            errors["MESSAGE_TOO_LARGE"] = "请求或结果超过消息上限。"
            errors["MAPPING_QUOTA_EXCEEDED"] = "回执超过可用映射额度。"
            if route.action != Action.ARCHIVE:
                errors["TEMPLATE_VERSION_CONFLICT"] = "同一能力包指定了多个版本。"
                errors["CONFLICT"] = "模板身份被占用或模板已归档。"
            if route.action == Action.CREATE:
                errors["IDEMPOTENCY_CONFLICT"] = "同一主体的请求号已用于不同输入。"
                example.update(
                    request_id="new-template-1",
                    config={"metadata": {"namespace": "demo", "name": "writer"}},
                )
                constraints.append("缺省配置组使用默认值。path_request 可省略，不能传 null。")
            else:
                errors["REVISION_CONFLICT"] = "预期修订与最新修订不一致。"
                example["expected_revision"] = 1
                if route.action == Action.UPDATE:
                    example["config"] = {"title": "写作"}
                    constraints.append(
                        "至少提供一个非 null 的可写字段。缺省或 null 保留旧值，空数组清空对应列表。"
                    )
        result[name] = {
            "handler": route.handler,
            "input": inputs,
            "output": _schema(output, "serialization"),
            "kind": "command" if command else "query",
            "semantics": _NOTES[route.action],
            "constraints": constraints,
            "example": example,
            "errors": errors,
            "retry": "可以重新读取，结果反映查询时的状态。",
        }
        if command:
            result[name].update(
                idempotency={
                    Action.CREATE: "同主体同号同输入返回首次回执，后续引用与归档不影响回执。",
                    Action.UPDATE: "按预期修订条件追加，旧修订重试不会重复写入。",
                    Action.ARCHIVE: "预期修订匹配时重复归档无新效果。",
                }[route.action],
                retry="复用原请求号和原输入。"
                if route.action == Action.CREATE
                else "结果未知时先调用 template_get 核对当前修订与归档状态。",
            )
    return result
