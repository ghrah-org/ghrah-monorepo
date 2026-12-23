"""已提交附件、归属核对与单次上传缓冲的独立端口。"""

from contextlib import AbstractContextManager
from typing import Protocol

from ...entity.room_attachments import Attachment, RoomState


class AttachmentReader(Protocol):
    def describe(self, project_id: str, room_id: str, attachment_id: str) -> Attachment | None:
        """按完整作用域读取元数据，不加载正文。"""
        ...

    def block(
        self, project_id: str, room_id: str, attachment_id: str, offset: int, count: int
    ) -> bytes:
        """只取指定归属与范围的字节。"""
        ...


class RoomStatus(Protocol):
    def state(self, project_id: str, room_id: str) -> RoomState | None:
        """核对项目与 Room 归属，并读取两级归档状态。"""
        ...


class AttachmentTransaction(RoomStatus, Protocol):
    def insert(self, project_id: str, room_id: str, attachment: Attachment, content: bytes) -> None:
        """仅插入新成品，不覆盖历史。"""
        ...


class AttachmentWriter(RoomStatus, Protocol):
    def transaction(self) -> AbstractContextManager[AttachmentTransaction]:
        """在同一短事务内复核并提交。"""
        ...


class UploadStream(Protocol):
    def append(self, block: bytes) -> None:
        """追加完整分块，短写也视为失败。"""
        ...

    def content(self, size: int) -> bytes:
        """返回长度核对通过的完整内容。"""
        ...

    def close(self) -> None:
        """释放临时文件。"""
        ...
