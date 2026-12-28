# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""VO 中的对象化动态数据：不可变对象树与未设置哨兵。

阶段 payload、任务 context 等由流水线写入的 JSON 段落不改变存储格式，
对外 VO 中以 ``ObjectValue`` / ``ArrayValue`` 承载，避免裸 dict/list 进入契约。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

__all__ = [
    "ArrayValue",
    "JsonValue",
    "ObjectValue",
    "Scalar",
    "UNSET",
    "UnsetType",
    "object_value",
]

type Scalar = str | int | float | bool | None


class UnsetType:
    """字段未设置（与 ``None`` 不同，编码时整键省略）。"""

    __slots__ = ()

    def __repr__(self) -> str:
        return "UNSET"


UNSET = UnsetType()


@dataclass(frozen=True, slots=True)
class ObjectValue:
    """不可变 JSON 对象：有序字段对；编码时恢复为同序 wire 对象。"""

    entries: tuple[tuple[str, JsonValue], ...] = ()

    def get(self, key: str, default: JsonValue = None) -> JsonValue:
        """按字段名取值；不存在时返回 ``default``。"""
        for name, value in self.entries:
            if name == key:
                return value
        return default

    def keys(self) -> tuple[str, ...]:
        """按 wire 顺序返回全部字段名。"""
        return tuple(name for name, _ in self.entries)


@dataclass(frozen=True, slots=True)
class ArrayValue:
    """不可变 JSON 数组。"""

    items: tuple[JsonValue, ...] = ()


type JsonValue = str | int | float | bool | None | ObjectValue | ArrayValue


def object_value(value: Any) -> JsonValue:
    """把已解析的 JSON 兼容值递归转为不可变对象树。"""
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, ObjectValue | ArrayValue):
        return value
    if isinstance(value, dict):
        return ObjectValue(tuple((str(key), object_value(item)) for key, item in value.items()))
    if isinstance(value, list | tuple):
        return ArrayValue(tuple(object_value(item) for item in value))
    return str(value)
