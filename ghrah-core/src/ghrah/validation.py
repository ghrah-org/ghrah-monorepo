"""Core 标识和文本输入的基本约束。"""

import json
import re

from .errors import CoreError


def encoded_size(text: str) -> int:
    """计算文本 JSON 值在 IPC 载荷中的 UTF-8 字节数。"""
    return len(json.dumps(text, ensure_ascii=False).encode("utf-8"))


def identifier(value: str, label: str) -> None:
    """校验用于目录索引或外部回执的标识。"""
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,128}", value):
        raise CoreError("INVALID_ARGUMENT", f"{label}无效")


def text_value(
    value: str, label: str, *, max_length: int | None, allow_blank: bool = False
) -> None:
    """校验可持久化的文本，避免将编码错误带到事务内。"""
    if not isinstance(value, str) or (not allow_blank and not value.strip()):
        raise CoreError("INVALID_ARGUMENT", f"{label}无效")
    try:
        value.encode("utf-8")
    except UnicodeError as exc:
        raise CoreError("INVALID_ARGUMENT", f"{label}编码无效") from exc
    if max_length is not None and len(value) > max_length:
        raise CoreError("INVALID_ARGUMENT", f"{label}过长")
