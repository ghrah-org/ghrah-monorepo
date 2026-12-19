"""模板协议和持久化共用的严格结构编解码。"""

import json
from dataclasses import fields, is_dataclass
from functools import cache

from pydantic import TypeAdapter

from ..entity.agent_assembly import CorePayload, CreationModelOptions
from ..entity.common import SubjectError
from ..entity.project_agents import ProjectAgent
from ..entity.template_config import CreateConfig, JsonObject, MemberSnapshot, TemplateDetail
from ..entity.template_dto import TemplateCreateInputDTO, TemplateUpdateInputDTO


def _value(value: object) -> object:
    if isinstance(value, JsonObject):
        return json.loads(value.encoded)
    if isinstance(value, tuple):
        return [_value(item) for item in value]
    if is_dataclass(value):
        return encode(value)
    if value is None or type(value) in (str, int, float, bool):
        return value
    raise TypeError("输出包含未声明的业务类型")


def encode(result: object) -> dict:
    """只沿声明字段展开，两个兼容扩展还原原 JSON。"""
    data = {field.name: _value(getattr(result, field.name)) for field in fields(result)}
    if isinstance(result, CreationModelOptions):
        return {key: value for key, value in data.items() if value is not None}
    if isinstance(result, CorePayload) and result.model_options is None:
        del data["model_options"]
    if isinstance(result, ProjectAgent) and result.deletion_state is None:
        del data["deletion_state"]
    return data


@cache
def _adapter(model: type) -> TypeAdapter:
    return TypeAdapter(model)


def _compatible(data: dict) -> dict:
    # 旧内核成员省略版本时，沿用原启动版本。只在两个明确的扩展字段接受任意 JSON 对象。
    result = data.copy()
    items = data.get("available_members")
    if isinstance(items, (list, tuple)):
        result["available_members"] = [
            {**item, "version": "0.1.0"}
            if isinstance(item, dict)
            and item.get("ability_type") == "kernel"
            and item.get("version") is None
            else item
            for item in items
        ]
    for group, key in (("model", "model_overrides"), ("context_policy", "window")):
        value = data.get(group)
        if isinstance(value, dict) and isinstance(value.get(key), dict):
            result[group] = {
                **value,
                key: {"encoded": json.dumps(value[key], ensure_ascii=False, allow_nan=False)},
            }
    return result


def decode[T](model: type[T], data: dict) -> T:
    """拒绝宽松类型转换和未知嵌套键，保留旧配置的有限兼容入口。"""
    if not isinstance(data, dict):
        raise SubjectError("INVALID_ARGUMENT", "请求参数必须为对象")
    try:
        if model in (TemplateCreateInputDTO, TemplateUpdateInputDTO) and isinstance(
            data.get("config"), dict
        ):
            data = {**data, "config": _compatible(data["config"])}
        elif model in (TemplateDetail, MemberSnapshot, CreateConfig):
            data = _compatible(data)
        return _adapter(model).validate_json(
            json.dumps(data, allow_nan=False), strict=True, extra="forbid"
        )
    except (ValueError, TypeError, RecursionError) as exc:
        raise SubjectError("INVALID_ARGUMENT", "请求参数无效") from exc
