"""项目目录共用的游标、条数和逐条 JSON 字节预算。"""

import json
from collections.abc import Iterable

from .common import SubjectError
from .identifiers import resource_id

PAGE_SIZE = 20
PAGE_BYTES = 38000


def page_args(cursor: str | None, limit: int, include_archived: bool = False) -> tuple[str, int]:
    """校验有界分页和筛选，额外读取一项以判断是否还有下一页。"""
    if type(limit) is not int or not 1 <= limit <= PAGE_SIZE or type(include_archived) is not bool:
        raise SubjectError("INVALID_ARGUMENT", "分页或筛选参数无效")
    return resource_id(cursor) if cursor is not None else "", limit + 1


def page_length(items: Iterable[dict], limit: int) -> int:
    """按公开条目实际大小截断，首条超限时禁止返回无法推进的空页。"""
    remaining = PAGE_BYTES
    count = 0
    for item in items:
        size = len(json.dumps(item, ensure_ascii=False).encode("utf-8"))
        if count == limit or size > remaining:
            if not count:
                raise SubjectError("RECORD_TOO_LARGE", "单条管理记录超过读取限制")
            break
        remaining -= size
        count += 1
    return count
