"""Room 附件的受理、持久化和有界字节读取。"""

import base64
import binascii
import sqlite3
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryFile
from time import monotonic
from typing import BinaryIO
from uuid import uuid4

from ghrah_kernel.channel_endpoint import DataEndpoint
from ghrah_kernel.provider import DownloadSource

from .projects import require_project
from .rooms import Rooms
from .storage import SubjectError, Write
from .validation import resource_id, text

MAX_BYTES = 8 << 20
CHUNK_BYTES = 32 << 10
MAX_RESERVATIONS = 64
RESERVATION_SECONDS = 300
RESERVE = "room_attachment_reserve"
BEGIN = "room_attachment_begin"
APPEND = "room_attachment_append"
FINISH = "room_attachment_finish"
ABORT = "room_attachment_abort"
READ = "room_attachment_read"
ACTIONS = (RESERVE, BEGIN, APPEND, FINISH, ABORT, READ)


def browser_routes() -> list[dict]:
    """向已授权的 Observer 发布 Room 附件路由。"""
    return [
        {"method": "POST", "path": "/api/project-room/attachment-reserve", "action": RESERVE},
        {"method": "POST", "path": "/api/project-room/attachment-read", "action": READ},
        {
            "method": "POST",
            "path": "/api/project-room/attachment-upload",
            "action": BEGIN,
            "upload": {
                "append": APPEND,
                "finish": FINISH,
                "abort": ABORT,
                "max_bytes": MAX_BYTES,
                "requires_upload_token": True,
            },
        },
    ]


@dataclass(slots=True)
class Upload:
    """绑定于 Room 的一次短期上传。"""

    project_id: str
    room_id: str
    until: float
    filename: str = ""
    stream: BinaryIO | None = None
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


class RoomAttachments:
    """以房间为边界读写附件，上传缓冲只在本次 Subject 实例内存在。"""

    def __init__(self, db: sqlite3.Connection, directory: Path) -> None:
        self._db = db
        self._rooms = Rooms(db)
        self._directory = directory
        self._uploads: dict[str, Upload] = {}

    def handlers(self) -> dict:
        """返回受信附件动作表。"""
        return dict(
            zip(
                ACTIONS,
                (self.reserve, self.begin, self.append, self.finish, self.abort, self.read),
                strict=True,
            )
        )

    def close(self) -> None:
        """撤回进程退出时仍在运行的上传。"""
        for key in tuple(self._uploads):
            self.abort(upload_id=key)

    def _writable(self, project_id: str, room_id: str) -> None:
        require_project(self._db, project_id, writable=True)
        if self._rooms.get(project_id=project_id, room_id=room_id)["archived"]:
            raise SubjectError("ROOM_READ_ONLY", "已归档 Room 无法上传附件")

    def _find(self, key: str) -> Upload:
        key = resource_id(key)
        item = self._uploads.get(key)
        if item is None or item.until < monotonic():
            self.abort(upload_id=key)
            raise SubjectError("NOT_FOUND", "附件上传已过期")
        return item

    def reserve(self, *, project_id: str, room_id: str) -> Write:
        """为可写 Room 创建一个短期上传令牌。"""
        self._writable(project_id, room_id)
        for key, item in tuple(self._uploads.items()):
            if item.until < monotonic():
                self.abort(upload_id=key)
        if len(self._uploads) >= MAX_RESERVATIONS:
            raise SubjectError("BUSY", "并行附件上传已达上限")
        key = uuid4().hex
        self._uploads[key] = Upload(project_id, room_id, monotonic() + RESERVATION_SECONDS)
        return Write({"upload_token": key}, True)

    def begin(self, *, filename: str, upload_token: str) -> Write:
        """消费 Room 上传令牌，建立临时文件。"""
        item = self._find(upload_token)
        self._writable(item.project_id, item.room_id)
        if item.stream is not None:
            raise SubjectError("CONFLICT", "上传令牌已使用")
        filename = text(filename, 255)
        if filename in {".", ".."} or any(
            character in "/\\" or ord(character) < 32 for character in filename
        ):
            raise SubjectError("INVALID_ARGUMENT", "附件文件名无效")
        item.filename = filename
        item.stream = TemporaryFile(dir=self._directory)
        return Write({"upload_id": upload_token}, True)

    def append(self, *, upload_id: str, data: str) -> Write:
        """接收一个由 Observer 转交的有界分块。"""
        item = self._find(upload_id)
        if not item.stream or not isinstance(data, str) or len(data) > ((CHUNK_BYTES + 2) // 3) * 4:
            raise SubjectError("INVALID_ARGUMENT", "上传分块无效")
        try:
            block = base64.b64decode(data, validate=True)
        except (ValueError, binascii.Error) as exc:
            raise SubjectError("INVALID_ARGUMENT", "上传分块编码无效") from exc
        if not block or len(block) > CHUNK_BYTES:
            raise SubjectError("INVALID_ARGUMENT", "上传分块无效")
        if item.size + len(block) > MAX_BYTES:
            raise SubjectError("TOO_LARGE", "附件超过大小上限")
        item.stream.write(block)
        item.size += len(block)
        item.until = monotonic() + RESERVATION_SECONDS
        return Write({"size": item.size}, True)

    def finish(self, *, upload_id: str) -> Write:
        """原子发布完整附件和它的持久 Room 引用。"""
        item = self._find(upload_id)
        try:
            self._writable(item.project_id, item.room_id)
            if not item.stream or not item.size:
                raise SubjectError("INVALID_ARGUMENT", "附件为空")
            item.stream.seek(0)
            data = item.stream.read()
            mime = _mime(data)
            self._db.execute(
                """INSERT INTO room_attachments
                (attachment_id, project_id, room_id, filename, mime, size, content)
                VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (upload_id, item.project_id, item.room_id, item.filename, mime, item.size, data),
            )
            return Write(self.describe(item.project_id, item.room_id, upload_id), True)
        finally:
            self.abort(upload_id=upload_id)

    def abort(self, *, upload_id: str) -> Write:
        """放弃未提交上传并释放临时文件。"""
        item = self._uploads.pop(resource_id(upload_id), None)
        if item is not None and item.stream is not None:
            with suppress(OSError):
                item.stream.close()
        return Write({}, item is not None)

    def describe(self, project_id: str, room_id: str, attachment_id: str) -> dict:
        """给授权调用方返回属于指定 Room 的附件元数据。"""
        row = self._db.execute(
            """SELECT attachment_id, filename, mime, size FROM room_attachments
            WHERE project_id = ? AND room_id = ? AND attachment_id = ?""",
            (resource_id(project_id), resource_id(room_id), resource_id(attachment_id)),
        ).fetchone()
        if row is None:
            raise SubjectError("NOT_FOUND", "Room 附件不存在")
        return dict(row)

    def read(
        self,
        *,
        project_id: str,
        room_id: str,
        attachment_id: str,
        offset: int = 0,
        metadata_only: bool = False,
    ) -> dict:
        """按 Room 范围读取元数据或一个有界附件块，归档后仍可读。"""
        metadata = self.describe(project_id, room_id, attachment_id)
        if type(offset) is not int or not 0 <= offset < metadata["size"]:
            raise SubjectError("INVALID_ARGUMENT", "附件读取偏移无效")
        if type(metadata_only) is not bool or (metadata_only and offset != 0):
            raise SubjectError("INVALID_ARGUMENT", "附件元数据读取不支持偏移")
        if metadata_only:
            return metadata
        block = self._chunk(project_id, room_id, attachment_id, offset)
        end = offset + len(block)
        return {
            **metadata,
            "offset": offset,
            "next_offset": end if end < metadata["size"] else None,
            "data": base64.b64encode(block).decode("ascii"),
        }

    def _chunk(self, project_id: str, room_id: str, attachment_id: str, offset: int) -> bytes:
        row = self._db.execute(
            """SELECT substr(content, ?, ?) FROM room_attachments
            WHERE project_id = ? AND room_id = ? AND attachment_id = ?""",
            (offset + 1, CHUNK_BYTES, project_id, room_id, attachment_id),
        ).fetchone()
        if row is None:
            raise SubjectError("NOT_FOUND", "Room 附件不存在")
        return row[0]

    def download(self, *, project_id: str, room_id: str, attachment_id: str) -> DownloadSource:
        """提供已核定 Room 的原始附件数据，每次有界读取后交给数据端点。"""
        metadata = self.describe(project_id, room_id, attachment_id)

        async def send(endpoint: DataEndpoint) -> None:
            for offset in range(0, metadata["size"], CHUNK_BYTES):
                block = self._chunk(project_id, room_id, attachment_id, offset)
                if len(block) != min(CHUNK_BYTES, metadata["size"] - offset):
                    raise SubjectError("STORAGE_UNAVAILABLE", "Room 附件长度发生变化")
                await endpoint.write(block)

        return DownloadSource(metadata, send)
