# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""仅用于内置动作的输入校验。明确拒绝的参数尚未交给资源操作。"""

import json

from .tables import KernelFault


class Rejected(KernelFault):  # noqa: N818
    """在执行前拒绝，允许报告本次请求没有产生效果。"""

    def __init__(self, message: str, *, code: str = "INVALID_ARGUMENT") -> None:
        super().__init__(code, message)


def _unique(pairs: list[tuple]) -> dict:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise Rejected("内置动作的字段不能重复")
    return result


def decode(payload: bytes | None) -> dict:
    """要求单个 JSON 对象，避免把畸形正文当成内核执行异常。"""
    if payload is not None:
        try:
            value = json.loads(payload, object_pairs_hook=_unique)
        except (ValueError, RecursionError) as exc:
            raise Rejected("内置动作的 JSON 正文无效") from exc
        if isinstance(value, dict):
            return value
    raise Rejected("内置动作需要对象参数")


def fields(args: dict, *required: str, optional: tuple[str, ...] = ()) -> None:
    """仅接受声明过的参数。"""
    if not set(required) <= args.keys() <= set(required + optional):
        raise Rejected(f"参数不匹配，必需字段 {required}，可选字段 {optional}")


def text(value: object) -> str:
    """拒绝空标识及不能编码到结果正文的孤立代理字符。"""
    if not isinstance(value, str) or not value:
        raise Rejected("标识须为非空字符串")
    try:
        value.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise Rejected("标识包含无效字符") from exc
    return value


def milliseconds(value: object, maximum: int) -> int:
    """预算按整数毫秒计，布尔值不能当作整数。"""
    if type(value) is not int or not 0 <= value <= maximum:
        raise Rejected(f"预算范围为 0..{maximum} ms")
    return value
