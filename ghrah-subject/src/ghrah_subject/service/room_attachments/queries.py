"""成品读取只依赖只读端口，不触碰上传或令牌。"""

from base64 import b64encode
from dataclasses import dataclass

from ...entity.common import StorageError, SubjectError
from ...entity.identifiers import resource_id
from ...entity.room_attachments import (
    CHUNK_BYTES,
    Attachment,
    RoomAttachmentReadInputDTO,
    RoomAttachmentReadOutputDTO,
)
from .ports import AttachmentReader


@dataclass(frozen=True, slots=True)
class RoomAttachmentQueries:
    reader: AttachmentReader

    def describe(self, project_id: str, room_id: str, attachment_id: str) -> Attachment:
        """聊天引用只读取归属已核定的成品元数据。"""
        item = self.reader.describe(
            resource_id(project_id), resource_id(room_id), resource_id(attachment_id)
        )
        if item is None:
            raise SubjectError("NOT_FOUND", "Room 附件不存在")
        return item

    def read(self, request: RoomAttachmentReadInputDTO) -> RoomAttachmentReadOutputDTO:
        """偏移按原字节计算，最后一个非空块返回空续读位置。"""
        item = self.describe(request.project_id, request.room_id, request.attachment_id)
        offset = request.offset
        if type(offset) is not int or not 0 <= offset < item.size:
            raise SubjectError("INVALID_ARGUMENT", "附件读取偏移无效")
        count = min(CHUNK_BYTES, item.size - offset)
        block = self.reader.block(
            request.project_id, request.room_id, request.attachment_id, offset, count
        )
        if len(block) != count:
            raise StorageError("附件内容长度与记录不符")
        end = offset + count
        return RoomAttachmentReadOutputDTO(
            item.attachment_id,
            item.filename,
            item.mime,
            item.size,
            offset,
            end if end < item.size else None,
            b64encode(block).decode("ascii"),
        )
