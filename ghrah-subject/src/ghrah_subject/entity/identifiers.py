"""资源身份、请求号与展示文本的无副作用校验。"""

import re

from .common import SubjectError


def resource_id(value: str) -> str:
    """校验 Subject 分配的资源标识。"""
    if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{32}", value):
        raise SubjectError("INVALID_ARGUMENT", "资源标识无效")
    return value


def request_key(value: str) -> str:
    """校验创建和挂载使用的请求标识。"""
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", value):
        raise SubjectError("INVALID_ARGUMENT", "请求编号无效")
    return value


def text(value: str, limit: int, *, empty: bool = False) -> str:
    """校验并规范化管理界面的文本输入。"""
    if not isinstance(value, str) or "\0" in value:
        raise SubjectError("INVALID_ARGUMENT", "文本无效")
    value = value.strip()
    try:
        size = len(value.encode("utf-8"))
    except UnicodeError as exc:
        raise SubjectError("INVALID_ARGUMENT", "文本编码无效") from exc
    if (not value and not empty) or size > limit:
        raise SubjectError("INVALID_ARGUMENT", "文本为空或超过允许长度")
    return value
