"""Agentconf 管理动作共用的参数校验与分页。"""

import json

from agentconf.models.secure import reveal
from ghrah_kernel.provider import ProviderFault
from pydantic import BaseModel


def read_text(value: str, *, empty: bool = False) -> str:
    """读取有界的标识、游标或筛选文本。"""
    if not isinstance(value, str) or len(value) > 1024 or (not empty and not value.strip()):
        raise ValueError("查询参数无效")
    return value


def changed_fields(config: dict, model: type[BaseModel]) -> dict:
    """校验局部修改，保留字段缺席与显式清空的区别。"""
    if not isinstance(config, dict):
        raise ValueError("配置必须为对象")
    validated = model.model_validate(config)
    return {key: reveal(getattr(validated, key)) for key in validated.model_fields_set}


def read_revision(revision: int) -> int:
    """读取可在浏览器和 Python 之间精确表达的修订号。"""
    if type(revision) is not int or not 1 <= revision <= 2**53 - 1:
        raise ValueError("资源修订无效")
    return revision


def page(values: list, cursor: str | None, key, view, *, limit: int = 64) -> dict:
    """在稳定游标及内核消息预算内构建一页读面。"""
    after = read_text(cursor) if cursor is not None else ""
    items = []
    remaining = 38000
    previous = after
    for item in sorted(values, key=key):
        marker = key(item)
        if marker <= after:
            continue
        result = view(item)
        size = len(json.dumps(result, ensure_ascii=False).encode()) + 1
        if len(items) == limit or size > remaining:
            if not items:
                raise ProviderFault("RECORD_TOO_LARGE", "配置记录超过读取上限", effect="NO_EFFECT")
            return {"items": items, "next_cursor": previous}
        items.append(result)
        previous = marker
        remaining -= size
    return {"items": items, "next_cursor": None}
