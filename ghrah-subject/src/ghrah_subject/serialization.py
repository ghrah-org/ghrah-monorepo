"""类型化记录与 JSON 值的结构转换，不依赖路由、存储或通信协议。"""

import json
from dataclasses import fields, is_dataclass
from functools import cache

from pydantic import TypeAdapter

from .entity.common import SubjectError
from .entity.template_config import JsonObject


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
    return {
        field.name: _value(getattr(result, field.name))
        for field in fields(result)
        if not field.metadata.get("omit_none") or getattr(result, field.name) is not None
    }


@cache
def adapter(model: type) -> TypeAdapter:
    """缓存结构适配器，供启动校验和解码共用。"""
    return TypeAdapter(model)


def _template_values(data: dict) -> dict:
    """补齐旧内核版本，将两个动态配置字段包装为不可变值。"""
    if not isinstance(data, dict):
        raise SubjectError("INVALID_ARGUMENT", "模板配置必须为对象")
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


def template_values(data: dict) -> dict:
    """将不可编码的扩展统一识别为无效结构。"""
    try:
        return _template_values(data)
    except (ValueError, TypeError, RecursionError) as exc:
        raise SubjectError("INVALID_ARGUMENT", "模板配置无效") from exc


def project_fields[T](model: type[T], data: dict) -> T:
    """按显式公开投影读取受信回包，嵌套对象同样丢弃额外字段。"""
    return adapter(model).validate_json(
        json.dumps(data, allow_nan=False), strict=True, extra="ignore"
    )


def strict_decode[T](model: type[T], data: dict) -> T:
    """拒绝宽松类型转换和未知嵌套键。"""
    if not isinstance(data, dict):
        raise SubjectError("INVALID_ARGUMENT", "请求参数必须为对象")
    try:
        return adapter(model).validate_json(
            json.dumps(data, allow_nan=False), strict=True, extra="forbid"
        )
    except (ValueError, TypeError, RecursionError) as exc:
        raise SubjectError("INVALID_ARGUMENT", "请求参数无效") from exc
