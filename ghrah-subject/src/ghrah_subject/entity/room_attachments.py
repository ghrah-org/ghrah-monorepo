"""Room 附件的作用域、分块与上传契约。"""

from dataclasses import dataclass

from .common import CommandResult, QueryResult

MAX_BYTES = 8 << 20
CHUNK_BYTES = 32 << 10
ENCODED_CHUNK = ((CHUNK_BYTES + 2) // 3) * 4
MAX_RESERVATIONS = 64
RESERVATION_SECONDS = 300


@dataclass(frozen=True, slots=True)
class RoomAttachmentReserveInputDTO:
    project_id: str
    room_id: str


@dataclass(frozen=True, slots=True)
class RoomAttachmentBeginInputDTO:
    upload_token: str
    filename: str


@dataclass(frozen=True, slots=True)
class RoomAttachmentAppendInputDTO:
    upload_id: str
    data: str


@dataclass(frozen=True, slots=True)
class RoomAttachmentFinishInputDTO:
    upload_id: str


@dataclass(frozen=True, slots=True)
class RoomAttachmentAbortInputDTO:
    upload_id: str


@dataclass(frozen=True, slots=True)
class RoomAttachmentReadInputDTO:
    project_id: str
    room_id: str
    attachment_id: str
    offset: int = 0
    metadata_only: bool = False


@dataclass(frozen=True, slots=True)
class Attachment:
    attachment_id: str
    filename: str
    mime: str
    size: int


@dataclass(frozen=True, slots=True)
class AttachmentBlock(Attachment):
    offset: int
    next_offset: int | None
    data: str


@dataclass(frozen=True, slots=True)
class RoomAttachmentReadOutputDTO(QueryResult):
    value: AttachmentBlock | Attachment


@dataclass(frozen=True, slots=True)
class Reservation:
    upload_token: str


@dataclass(frozen=True, slots=True)
class UploadStarted:
    upload_id: str


@dataclass(frozen=True, slots=True)
class UploadProgress:
    size: int


@dataclass(frozen=True, slots=True)
class UploadAborted:
    """取消成功只返回空对象。"""


@dataclass(frozen=True, slots=True)
class RoomAttachmentReserveOutputDTO(CommandResult):
    value: Reservation


@dataclass(frozen=True, slots=True)
class RoomAttachmentBeginOutputDTO(CommandResult):
    value: UploadStarted


@dataclass(frozen=True, slots=True)
class RoomAttachmentAppendOutputDTO(CommandResult):
    value: UploadProgress


@dataclass(frozen=True, slots=True)
class RoomAttachmentFinishOutputDTO(CommandResult):
    value: Attachment


@dataclass(frozen=True, slots=True)
class RoomAttachmentAbortOutputDTO(CommandResult):
    value: UploadAborted


@dataclass(frozen=True, slots=True)
class RoomState:
    project_archived: bool
    room_archived: bool
