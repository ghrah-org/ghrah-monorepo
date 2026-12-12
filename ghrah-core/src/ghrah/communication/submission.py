"""固定会话的持久受理参数与结果。"""

import re
from dataclasses import dataclass

from ghrah.chat.content import ContentBlock, block_text, content_blocks
from ghrah.errors import CoreError
from ghrah.validation import MAX_TEXT_BYTES, encoded_size, identifier


class InputError(CoreError):
    """受理前已核定的输入错误。"""


@dataclass(frozen=True, slots=True)
class Submission:
    """单会话的幂等请求键和原始文本。"""

    client_request_id: str
    text: str
    blocks: tuple[ContentBlock, ...] = ()
    purpose: str = "task"
    target_turn_id: str | None = None

    def __post_init__(self) -> None:
        if self.purpose not in ("task", "supplement", "targeted") or (
            (self.purpose == "targeted") != (self.target_turn_id is not None)
        ):
            raise InputError("INVALID_ARGUMENT", "投递用途和指定轮次不匹配")
        if self.target_turn_id is not None:
            identifier(self.target_turn_id, "目标轮次标识")
        if not isinstance(self.client_request_id, str) or not re.fullmatch(
            r"[A-Za-z0-9_-]{1,128}", self.client_request_id
        ):
            raise InputError("INVALID_ARGUMENT", "客户端请求编号无效")
        if (
            not isinstance(self.blocks, tuple)
            or any(not isinstance(block, ContentBlock) for block in self.blocks)
            or not isinstance(self.text, str)
            or (not self.blocks and not self.text.strip())
        ):
            raise InputError("INVALID_ARGUMENT", "请输入文本消息或添加附件")
        if self.blocks:
            content_blocks([block.wire() for block in self.blocks])
            if self.text != block_text(self.blocks):
                raise InputError("INVALID_ARGUMENT", "消息文本和内容块不一致")
        try:
            size = encoded_size(self.text)
        except UnicodeError as exc:
            raise InputError("INVALID_ARGUMENT", "消息编码无效") from exc
        if size > MAX_TEXT_BYTES:
            raise InputError("INVALID_ARGUMENT", "消息超过 4096 字节")


@dataclass(frozen=True, slots=True)
class Acceptance:
    """持久受理回执，重复请求沿用最初的消息与轮次身份。"""

    turn_id: str
    message_id: str
    client_request_id: str
    state: str
    created: bool
