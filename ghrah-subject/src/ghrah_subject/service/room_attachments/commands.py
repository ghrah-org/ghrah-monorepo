"""上传令牌绑定原室，临时文件与最终短写事务各有独立的生命周期。"""

from base64 import b64decode
from collections.abc import Callable
from dataclasses import dataclass, field

from ...entity.common import StorageError, SubjectError
from ...entity.identifiers import resource_id, text
from ...entity.room_attachments import (
    CHUNK_BYTES,
    ENCODED_CHUNK,
    MAX_BYTES,
    MAX_RESERVATIONS,
    RESERVATION_SECONDS,
    Attachment,
    Reservation,
    RoomAttachmentAbortInputDTO,
    RoomAttachmentAbortOutputDTO,
    RoomAttachmentAppendInputDTO,
    RoomAttachmentAppendOutputDTO,
    RoomAttachmentBeginInputDTO,
    RoomAttachmentBeginOutputDTO,
    RoomAttachmentFinishInputDTO,
    RoomAttachmentFinishOutputDTO,
    RoomAttachmentReserveInputDTO,
    RoomAttachmentReserveOutputDTO,
    UploadAborted,
    UploadProgress,
    UploadStarted,
)
from .ports import AttachmentWriter, RoomStatus, UploadStream


@dataclass(slots=True)
class _Upload:
    project_id: str
    room_id: str
    until: float
    filename: str = ""
    stream: UploadStream | None = None
    size: int = 0


def _mime(data: bytes) -> str:
    if data.startswith(b"\x89PNG\r\n\x1a\n") and data[12:16] == b"IHDR":
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        return "image/webp"
    return "application/octet-stream"


def _writable(reader: RoomStatus, project_id: str, room_id: str) -> None:
    state = reader.state(project_id, room_id)
    if state is None:
        raise SubjectError("NOT_FOUND", "项目下没有该 Room")
    if state.project_archived:
        raise SubjectError("PROJECT_ARCHIVED", "请先恢复已归档的项目")
    if state.room_archived:
        raise SubjectError("ROOM_READ_ONLY", "已归档 Room 无法上传附件")


@dataclass(slots=True)
class RoomAttachmentCommands:
    writer: AttachmentWriter
    open_stream: Callable[[], UploadStream]
    clock: Callable[[], float]
    new_id: Callable[[], str]
    _uploads: dict[str, _Upload] = field(init=False, default_factory=dict, repr=False)

    def _discard(self, key: str) -> bool:
        item = self._uploads.pop(key, None)
        if item is not None and item.stream is not None:
            item.stream.close()
        return item is not None

    def close(self) -> None:
        """在宿主退出时撤回全部未完成上传。"""
        for key in tuple(self._uploads):
            self._discard(key)

    def expire(self) -> None:
        """清理过期的预留和临时流，独立于成品读取。"""
        now = self.clock()
        for key, item in tuple(self._uploads.items()):
            if item.until <= now:
                self._discard(key)

    def _find(self, key: str) -> _Upload:
        item = self._uploads.get(resource_id(key))
        if item is None or item.until <= self.clock():
            self._discard(key)
            raise SubjectError("NOT_FOUND", "附件上传已过期")
        return item

    def reserve(self, request: RoomAttachmentReserveInputDTO) -> RoomAttachmentReserveOutputDTO:
        """为指定室分配短期令牌，开始前不打开文件。"""
        project, room = resource_id(request.project_id), resource_id(request.room_id)
        _writable(self.writer, project, room)
        self.expire()
        if len(self._uploads) >= MAX_RESERVATIONS:
            raise SubjectError("BUSY", "并行附件上传已达上限")
        key = resource_id(self.new_id())
        if key in self._uploads:
            raise StorageError("上传编号重复")
        self._uploads[key] = _Upload(project, room, self.clock() + RESERVATION_SECONDS)
        return RoomAttachmentReserveOutputDTO(Reservation(key), True)

    def begin(self, request: RoomAttachmentBeginInputDTO) -> RoomAttachmentBeginOutputDTO:
        """核定原室仍可写，拒绝覆盖已经打开的流。"""
        key = request.upload_token
        item = self._find(key)
        _writable(self.writer, item.project_id, item.room_id)
        if item.stream is not None:
            raise SubjectError("CONFLICT", "上传令牌已使用")
        filename = text(request.filename, 255)
        if filename in {".", ".."} or any(c in "/\\" or ord(c) < 32 for c in filename):
            raise SubjectError("INVALID_ARGUMENT", "附件文件名无效")
        try:
            item.stream = self.open_stream()
        except StorageError:
            self._discard(key)
            raise
        item.filename = filename
        return RoomAttachmentBeginOutputDTO(UploadStarted(key), True)

    def append(self, request: RoomAttachmentAppendInputDTO) -> RoomAttachmentAppendOutputDTO:
        """只有成功写入完整块才累计字节数并延长令牌有效期。"""
        item = self._find(request.upload_id)
        data = request.data
        if item.stream is None or not isinstance(data, str) or len(data) > ENCODED_CHUNK:
            raise SubjectError("INVALID_ARGUMENT", "上传分块无效")
        try:
            block = b64decode(data, validate=True)
        except ValueError as exc:
            raise SubjectError("INVALID_ARGUMENT", "上传分块编码无效") from exc
        if not block or len(block) > CHUNK_BYTES:
            raise SubjectError("INVALID_ARGUMENT", "上传分块无效")
        if item.size + len(block) > MAX_BYTES:
            raise SubjectError("TOO_LARGE", "附件超过大小上限")
        try:
            item.stream.append(block)
        except StorageError:
            self._discard(request.upload_id)
            raise
        item.size += len(block)
        item.until = self.clock() + RESERVATION_SECONDS
        return RoomAttachmentAppendOutputDTO(UploadProgress(item.size), True)

    def finish(self, request: RoomAttachmentFinishInputDTO) -> RoomAttachmentFinishOutputDTO:
        """在锁外准备内容，锁内复核归属与可写资格，成功和失败都关闭上传。"""
        key = request.upload_id
        item = self._find(key)
        try:
            _writable(self.writer, item.project_id, item.room_id)
            if item.stream is None or not item.size:
                raise SubjectError("INVALID_ARGUMENT", "附件为空")
            data = item.stream.content(item.size)
            result = Attachment(key, item.filename, _mime(data), item.size)
            with self.writer.transaction() as tx:
                _writable(tx, item.project_id, item.room_id)
                tx.insert(item.project_id, item.room_id, result, data)
            return RoomAttachmentFinishOutputDTO(result, True)
        finally:
            self._discard(key)

    def abort(self, request: RoomAttachmentAbortInputDTO) -> RoomAttachmentAbortOutputDTO:
        """取消不触碰成品，重复取消不产生效果。"""
        return RoomAttachmentAbortOutputDTO(
            UploadAborted(), self._discard(resource_id(request.upload_id))
        )
