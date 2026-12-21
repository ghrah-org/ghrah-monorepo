"""可持久化的文本和 Room 附件引用。"""

import re
from dataclasses import dataclass
from typing import Literal

from ghrah.legacy.errors import CoreError
from ghrah.legacy.validation import (
    MAX_TEXT_BYTES,
    encoded_size,
)

MAX_BLOCKS = 8


@dataclass(frozen=True, slots=True)
class ContentBlock:
    """文本块或一个由 Subject 核定的附件标识。"""

    type: Literal["text", "image", "file"]
    value: str

    def wire(self) -> dict[str, str]:
        """输出持久消息与 IPC 共用的键值形状。"""
        key = "text" if self.type == "text" else "attachment_id"
        return {"type": self.type, key: self.value}


def content_blocks(raw: object) -> tuple[ContentBlock, ...]:
    """校验有序块的数量、形状、附件标识及文本总大小。"""
    if not isinstance(raw, list) or len(raw) > MAX_BLOCKS:
        raise CoreError("INVALID_ARGUMENT", "消息内容块超出限制")
    blocks = []
    for item in raw:
        if not isinstance(item, dict):
            raise CoreError("INVALID_ARGUMENT", "消息内容块无效")
        kind = item.get("type")
        if kind == "text" and item.keys() == {"type", "text"}:
            value = item["text"]
            if isinstance(value, str) and value.strip():
                blocks.append(ContentBlock("text", value))
                continue
        if kind in ("image", "file") and item.keys() == {"type", "attachment_id"}:
            value = item["attachment_id"]
            if isinstance(value, str) and re.fullmatch(r"[0-9a-f]{32}", value):
                blocks.append(ContentBlock(kind, value))
                continue
        raise CoreError("INVALID_ARGUMENT", "消息内容块无效")
    try:
        size = encoded_size(block_text(tuple(blocks)))
    except UnicodeError as exc:
        raise CoreError("INVALID_ARGUMENT", "消息编码无效") from exc
    if size > MAX_TEXT_BYTES:
        raise CoreError("INVALID_ARGUMENT", "消息超过 4096 字节")
    return tuple(blocks)


def block_text(blocks: tuple[ContentBlock, ...]) -> str:
    """投影已有文本消费者可读的文本字段。"""
    return "\n".join(block.value for block in blocks if block.type == "text")
