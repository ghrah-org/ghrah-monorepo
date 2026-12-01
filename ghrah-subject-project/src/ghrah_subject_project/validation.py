"""Project 管理资源的输入、修订和分页约束。"""

import json
import re

from .storage import SubjectError

PAGE_SIZE = 20
PAGE_BYTES = 38000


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


def revision_number(expected: int) -> None:
    """检查请求携带有效的修订编号。"""
    if type(expected) is not int or expected < 0:
        raise SubjectError("INVALID_ARGUMENT", "修订无效")


def revision(expected: int, current: int) -> None:
    """在写入之前核对调用方读取的修订。"""
    revision_number(expected)
    if expected != current:
        raise SubjectError("REVISION_CONFLICT", "记录已变化，请刷新后重试")


def page_args(cursor: str | None, limit: int, include_archived: bool = False) -> tuple[str, int]:
    """校验有界分页和归档筛选。"""
    if type(limit) is not int or not 1 <= limit <= PAGE_SIZE or type(include_archived) is not bool:
        raise SubjectError("INVALID_ARGUMENT", "分页或筛选参数无效")
    return resource_id(cursor) if cursor is not None else "", limit + 1


def page(items: list[dict], limit: int, key: str) -> dict:
    """返回本页和可用于继续读取的不透明游标。"""
    batch = []
    remaining = PAGE_BYTES
    for item in items:
        size = len(json.dumps(item, ensure_ascii=False).encode("utf-8"))
        if len(batch) == limit or size > remaining:
            if not batch:
                raise SubjectError("RECORD_TOO_LARGE", "单条管理记录超过读取限制")
            return {"items": batch, "next_cursor": batch[-1][key]}
        batch.append(item)
        remaining -= size
    return {"items": batch, "next_cursor": None}
