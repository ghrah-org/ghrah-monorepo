# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""严格入参解码与 VO 出站编码（唯一编码口径）。"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import MISSING, fields, is_dataclass
from enum import Enum
from pathlib import Path
from types import MappingProxyType, UnionType
from typing import Any, Literal, Union, get_args, get_origin, get_type_hints

from ghrah_evolution.entity.results import ArrayVO
from ghrah_evolution.entity.values import UNSET, ArrayValue, ObjectValue
from ghrah_evolution.routing.actions import Action
from ghrah_evolution.routing.errors import EvolutionContractError, InvalidArgumentsError

__all__ = ["decode_input", "encode_outcome", "encode_vo"]

_MAPPING_ORIGINS = (dict, Mapping)


def decode_input(input_type: type[Any], arguments: object) -> Any:
    """把调用方传入的 JSON 对象严格解码成输入 DTO；未知/缺失/类型错立即失败。"""
    if arguments is None:
        arguments = {}
    if not isinstance(arguments, dict):
        raise InvalidArgumentsError("动作参数必须是对象")
    if not isinstance(input_type, type) or not is_dataclass(input_type):
        raise TypeError(f"路由输入类型必须是 dataclass: {input_type!r}")
    return _decode_dataclass(input_type, arguments)


def _decode_dataclass(input_type: type[Any], payload: Mapping[str, Any]) -> Any:
    declared = {field.name: field for field in fields(input_type)}
    hints = get_type_hints(input_type)
    unknown = set(payload) - set(declared)
    if unknown:
        raise InvalidArgumentsError(f"未知参数: {', '.join(sorted(unknown))}")
    values: dict[str, Any] = {}
    missing: list[str] = []
    for name, field in declared.items():
        if name in payload:
            values[name] = _decode_value(hints[name], payload[name], name)
        elif field.default is MISSING and field.default_factory is MISSING:
            missing.append(name)
    if missing:
        raise InvalidArgumentsError(f"缺少参数: {', '.join(missing)}")
    return input_type(**values)


def _decode_value(annotation: Any, value: Any, name: str) -> Any:
    origin = get_origin(annotation)
    if origin is Union or origin is UnionType:
        args = get_args(annotation)
        if value is None and type(None) in args:
            return None
        members = [item for item in args if item is not type(None)]
        if len(members) != 1:
            raise InvalidArgumentsError(f"参数 {name} 的联合类型不受支持")
        return _decode_value(members[0], value, name)
    if origin is Literal:
        for allowed in get_args(annotation):
            if type(value) is type(allowed) and value == allowed:
                return value
        raise InvalidArgumentsError(f"参数 {name} 取值非法: {value!r}")
    if origin is tuple or origin is list:
        args = get_args(annotation)
        if not isinstance(value, list | tuple):
            raise InvalidArgumentsError(f"参数 {name} 必须是数组")
        if len(args) == 2 and args[1] is Ellipsis:
            return tuple(_decode_value(args[0], item, name) for item in value)
        if args:
            if len(value) != len(args):
                raise InvalidArgumentsError(f"参数 {name} 的数组长度应为 {len(args)}")
            return tuple(
                _decode_value(arg, item, name) for arg, item in zip(args, value, strict=True)
            )
        return tuple(value)
    if origin in _MAPPING_ORIGINS:
        if not isinstance(value, Mapping):
            raise InvalidArgumentsError(f"参数 {name} 必须是对象")
        args = get_args(annotation)
        value_type = args[1] if len(args) > 1 else Any
        decoded: dict[str, Any] = {}
        for key, item in value.items():
            if not isinstance(key, str):
                raise InvalidArgumentsError(f"参数 {name} 的映射键必须是字符串")
            decoded[key] = _decode_value(value_type, item, name)
        return MappingProxyType(decoded)
    if annotation is Any:
        return value
    if annotation is type(None):
        if value is None:
            return None
        raise InvalidArgumentsError(f"参数 {name} 类型应为 NoneType")
    if isinstance(annotation, type) and is_dataclass(annotation):
        if not isinstance(value, dict):
            raise InvalidArgumentsError(f"参数 {name} 必须是对象")
        return _decode_dataclass(annotation, value)
    if isinstance(annotation, type):
        if annotation is bool:
            if not isinstance(value, bool):
                raise InvalidArgumentsError(f"参数 {name} 类型应为 bool")
            return value
        if annotation is int:
            if isinstance(value, bool) or not isinstance(value, int):
                raise InvalidArgumentsError(f"参数 {name} 类型应为 int")
            return value
        if annotation is float:
            if isinstance(value, bool) or not isinstance(value, int | float):
                raise InvalidArgumentsError(f"参数 {name} 类型应为 float")
            return float(value)
        if annotation is str:
            if not isinstance(value, str):
                raise InvalidArgumentsError(f"参数 {name} 类型应为 str")
            return value
        if not isinstance(value, annotation):
            raise InvalidArgumentsError(f"参数 {name} 类型应为 {annotation.__name__}")
        return value
    raise InvalidArgumentsError(f"参数 {name} 的类型声明不受支持")


def encode_vo(action: Action, value: Any) -> Any:
    """按动作的 VO 注册表校验并编码为与既有 wire 完全一致的 JSON 值。"""
    from ghrah_evolution.routing.vo_contract import VO_TYPES

    vo_type = VO_TYPES.get(action)
    if vo_type is None:
        raise EvolutionContractError(f"动作 {action.value} 未登记 VO 类型")
    if not isinstance(value, vo_type):
        raise EvolutionContractError(f"动作 {action.value} 的返回值类型不是约定的 VO")
    return _wire(value)


def encode_outcome(action: Action, outcome: Any) -> tuple[Any, str]:
    """把一次执行结果编码为 (wire 值, effect)。"""
    return encode_vo(action, outcome.value), outcome.effect


def _wire(value: Any) -> Any:
    if value is None or isinstance(value, str | int | float | bool):
        return value
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, ObjectValue):
        return {name: _wire(item) for name, item in value.entries}
    if isinstance(value, ArrayValue):
        return [_wire(item) for item in value.items]
    if isinstance(value, ArrayVO):
        return [_wire(item) for item in value.items]
    if is_dataclass(value) and not isinstance(value, type):
        encoded: dict[str, Any] = {}
        for field in fields(value):
            item = getattr(value, field.name)
            if item is UNSET:
                continue
            encoded[field.name] = _wire(item)
        return encoded
    if isinstance(value, tuple | list):
        return [_wire(item) for item in value]
    raise EvolutionContractError(f"VO 含未对象化的 dict 或未知类型: {type(value).__name__}")
