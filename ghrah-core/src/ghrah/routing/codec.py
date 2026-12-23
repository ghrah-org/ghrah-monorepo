"""路由层唯一的入参解码器：原始映射 → 分动作 DTO。"""

import re
import types
import typing
from collections.abc import Mapping
from dataclasses import MISSING, fields, is_dataclass
from typing import Any, Union, get_args, get_origin, get_type_hints

from ghrah.entity import VO, ActionOutcome
from ghrah.entity.common import PresenceDTO
from ghrah.routing.actions import Action
from ghrah.routing.errors import (
    InvalidArgumentsError,
    RoutingError,
)
from ghrah.routing.vo_contract import VO_TYPES

_NONE_TYPE = type(None)
_UNION_ORIGINS = (Union, types.UnionType)
_LIST_ORIGINS = (list,)
_DICT_ORIGINS = (dict,)
_TUPLE_ORIGINS = (tuple,)
_SET_ORIGINS = (set, frozenset)
_MAPPING_ORIGINS = (Mapping,)


def decode_input(input_type: type[Any], arguments: object) -> Any:
    """把协议原始参数按动作 DTO 的字段声明完成严格校验并构造 DTO。"""
    if not isinstance(input_type, type) or not is_dataclass(input_type):
        raise InvalidArgumentsError(f"不支持的 Core 动作输入类型: {input_type!r}")
    if not isinstance(arguments, Mapping):
        raise InvalidArgumentsError
    unknown_keys = [key for key in arguments if not isinstance(key, str)]
    if unknown_keys:
        raise InvalidArgumentsError("Core 动作参数键必须为字符串")
    specs = tuple(field for field in fields(input_type) if field.init)
    declared = {field.name for field in specs}
    extras = sorted(str(key) for key in arguments if key not in declared)
    if extras:
        raise InvalidArgumentsError(f"Core 动作参数存在未知字段: {', '.join(extras)}")
    try:
        hints = get_type_hints(input_type)
    except Exception:  # pragma: no cover - 注解解析失败时退化为宽松字段
        hints = {}
    values: dict[str, Any] = {}
    for field in specs:
        if field.name not in arguments:
            if field.default is MISSING and field.default_factory is MISSING:
                raise InvalidArgumentsError(f"Core 动作参数缺少字段: {field.name}")
            continue
        annotation = hints.get(field.name, field.type)
        values[field.name] = _coerce(annotation, arguments[field.name], field.name)
    try:
        dto = input_type(**values)
        if isinstance(dto, PresenceDTO):
            object.__setattr__(dto, "_present", frozenset(values))
        return dto
    except (TypeError, ValueError) as exc:
        raise InvalidArgumentsError(f"Core 动作参数无法构造输入 DTO: {exc}") from exc


def _coerce(annotation: Any, value: Any, path: str) -> Any:
    """按 DTO 字段声明校验并归一化单个字段值。"""
    if annotation is Any or annotation is object or annotation is typing.Any:
        return value
    if isinstance(annotation, str):
        return _coerce_resolved(annotation, value, path)
    origin = get_origin(annotation)
    args = get_args(annotation)
    if origin in _UNION_ORIGINS:
        for option in args:
            if option is _NONE_TYPE:
                if value is None:
                    return None
                continue
            try:
                return _coerce(option, value, path)
            except InvalidArgumentsError:
                continue
        raise InvalidArgumentsError(f"Core 动作参数类型错误: {path}")
    if annotation is _NONE_TYPE:
        if value is None:
            return None
        raise InvalidArgumentsError(f"Core 动作参数类型错误: {path}")
    if origin in _LIST_ORIGINS or annotation is list:
        if not isinstance(value, list):
            raise InvalidArgumentsError(f"Core 动作参数类型错误: {path}")
        item_type = args[0] if args else Any
        return [_coerce(item_type, item, f"{path}[{index}]") for index, item in enumerate(value)]
    if origin in _DICT_ORIGINS or annotation is dict:
        if not isinstance(value, Mapping):
            raise InvalidArgumentsError(f"Core 动作参数类型错误: {path}")
        key_type = args[0] if args else Any
        value_type = args[1] if len(args) > 1 else Any
        coerced: dict[Any, Any] = {}
        for key, item in value.items():
            validated_key = _coerce(key_type, key, f"{path}.key")
            if validated_key in coerced:
                raise InvalidArgumentsError(f"Core 动作参数存在重复键: {path}")
            coerced[validated_key] = _coerce(value_type, item, f"{path}[{key!r}]")
        return coerced
    if origin in _MAPPING_ORIGINS or annotation is Mapping:
        if not isinstance(value, Mapping):
            raise InvalidArgumentsError(f"Core 动作参数类型错误: {path}")
        key_type = args[0] if args else Any
        value_type = args[1] if len(args) > 1 else Any
        return {
            _coerce(key_type, key, f"{path}.key"): _coerce(value_type, item, f"{path}[{key!r}]")
            for key, item in value.items()
        }
    if origin in _TUPLE_ORIGINS or annotation is tuple:
        if not isinstance(value, tuple):
            raise InvalidArgumentsError(f"Core 动作参数类型错误: {path}")
        if not args:
            return tuple(value)
        if len(args) == 2 and args[1] is Ellipsis:
            return tuple(_coerce(args[0], item, path) for item in value)
        if len(args) != len(value):
            raise InvalidArgumentsError(f"Core 动作参数类型错误: {path}")
        return tuple(
            _coerce(item_type, item, path) for item_type, item in zip(args, value, strict=True)
        )
    if origin in _SET_ORIGINS or annotation in (set, frozenset):
        if not isinstance(value, (set, frozenset)):
            raise InvalidArgumentsError(f"Core 动作参数类型错误: {path}")
        item_type = args[0] if args else Any
        converted = {_coerce(item_type, item, path) for item in value}
        return frozenset(converted) if annotation is frozenset else converted
    if origin is typing.Literal:
        if value not in args or any(
            type(value) is not type(option) and option is not None for option in args
        ):
            raise InvalidArgumentsError(f"Core 动作参数类型错误: {path}")
        return value
    if isinstance(annotation, type) and is_dataclass(annotation):
        if isinstance(value, annotation):
            return value
        if not isinstance(value, Mapping):
            raise InvalidArgumentsError(f"Core 动作参数类型错误: {path}")
        return decode_input(annotation, value)
    if annotation is str:
        if isinstance(value, str):
            return value
    elif annotation is bool:
        if isinstance(value, bool):
            return value
    elif annotation is int:
        if isinstance(value, int) and not isinstance(value, bool):
            return value
    elif annotation is float:
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return float(value)
    elif annotation is memoryview:
        if isinstance(value, memoryview):
            return value
    elif annotation is bytes:
        if isinstance(value, bytes):
            return value
    elif annotation is bytearray:
        if isinstance(value, bytearray):
            return value
    elif annotation is type(None):
        if value is None:
            return None
    else:
        # 未识别的注解只允许原样传递，避免静默丢弃字段值。
        return value
    raise InvalidArgumentsError(f"Core 动作参数类型错误: {path}")


def _coerce_resolved(annotation: str, value: Any, path: str) -> Any:
    """处理无法解析为真实类型的字符串注解。"""
    aliases: dict[str, Any] = {
        "str": str,
        "int": int,
        "float": float,
        "bool": bool,
        "dict": dict,
        "list": list,
        "memoryview": memoryview,
        "Any": Any,
    }
    resolved = aliases.get(annotation)
    if resolved is None:
        return value
    return _coerce(resolved, value, path)


def _check_creation_receipt(value: object) -> None:
    """创建回执采用封闭字段集，不沿用旧动作的扩展字段回写。"""
    if (
        isinstance(value, Mapping)
        and type(value.get("request_id")) is str
        and re.fullmatch(r"[A-Za-z0-9_.-]{1,128}", value["request_id"])
        and type(value.get("state")) is str
    ):
        if value.keys() == {"request_id", "state"} and value["state"] == "absent":
            return
        if (
            value.keys() == {"request_id", "state", "agent_id", "retirement_state"}
            and value["state"] == "committed"
            and type(value["agent_id"]) is str
            and re.fullmatch(r"[0-9a-f]{32}", value["agent_id"])
            and type(value["retirement_state"]) is str
            and value["retirement_state"] in ("live", "retiring", "retired")
        ):
            return
    raise RoutingError("INTERNAL_ERROR", "创建回执不符合查询契约")


def decode_vo(action: Action, value: object) -> object:
    """把下游原始结果转换为动作声明的输出 VO，并保留扩展字段用于线上回写。"""
    from ghrah_kernel.mapping import MappingWindow

    output_type = VO_TYPES[action]
    if output_type is MappingWindow:
        return value
    if action is Action.AGENT_CREATION_GET:
        _check_creation_receipt(value.as_wire() if isinstance(value, output_type) else value)
    if isinstance(value, output_type):
        return value
    if not isinstance(value, Mapping):
        raise RoutingError("INTERNAL_ERROR", f"Core 动作 {action.value} 的输出不是映射")
    hints = get_type_hints(output_type)
    declared = {item.name for item in fields(output_type) if item.init}
    values: dict[str, Any] = {}
    extras: dict[str, Any] = {}
    for key, item in value.items():
        if not isinstance(key, str):
            raise RoutingError("INTERNAL_ERROR", f"Core 动作 {action.value} 的输出键必须为字符串")
        if key in declared:
            values[key] = _coerce(hints.get(key, Any), item, key)
        else:
            extras[key] = item
    try:
        vo = output_type(**values)
    except (TypeError, ValueError) as exc:
        raise RoutingError("INTERNAL_ERROR", f"Core 动作输出无法构造 VO: {exc}") from exc
    object.__setattr__(vo, "_extra", extras)
    object.__setattr__(vo, "_present", frozenset(values))
    return vo


def encode_vo(result: object) -> ActionOutcome:
    """确认门面返回统一结果，且结果值已经是显式声明的输出类型。"""
    from ghrah_kernel.mapping import MappingWindow

    if not isinstance(result, ActionOutcome):
        raise RoutingError("INTERNAL_ERROR", "Core 门面必须返回 ActionOutcome")
    if not isinstance(result.value, (VO, MappingWindow)):
        raise RoutingError("INTERNAL_ERROR", "Core 门面输出值必须是声明的输出 VO")
    return result
