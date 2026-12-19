"""Project 管理资源的输入、修订和分页约束。"""

from .entity.identifiers import request_key as request_key
from .entity.identifiers import resource_id as resource_id
from .entity.identifiers import text as text
from .entity.paging import PAGE_BYTES as PAGE_BYTES
from .entity.paging import PAGE_SIZE as PAGE_SIZE
from .entity.paging import page_args as page_args
from .entity.paging import page_length
from .results import SubjectError


def revision_number(expected: int) -> None:
    """检查请求携带有效的修订编号。"""
    if type(expected) is not int or expected < 0:
        raise SubjectError("INVALID_ARGUMENT", "修订无效")


def revision(expected: int, current: int) -> None:
    """在写入之前核对调用方读取的修订。"""
    revision_number(expected)
    if expected != current:
        raise SubjectError("REVISION_CONFLICT", "记录已变化，请刷新后重试")


def page(items: list[dict], limit: int, key: str) -> dict:
    """返回本页和可用于继续读取的不透明游标。"""
    count = page_length(items, limit)
    cursor = items[count - 1][key] if count < len(items) else None
    return {"items": items[:count], "next_cursor": cursor}
