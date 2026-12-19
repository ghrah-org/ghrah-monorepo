"""Subject 实例外观的修订、图片暂存和原子保存。"""

import asyncio
import base64
import sqlite3
from dataclasses import dataclass, field
from uuid import uuid4

from .appearance_image import image_format
from .legacy_handlers import unique_handlers
from .storage import SubjectError, Write, transaction
from .validation import resource_id, revision_number, text

HTTP_ROOT = "/api/subject/appearance"
READ = "appearance_read"
SAVE = "appearance_save"
IMAGE_READ = "appearance_image_read"
BEGIN = "appearance_upload_begin"
APPEND = "appearance_upload_append"
FINISH = "appearance_upload_finish"
ABORT = "appearance_upload_abort"
ACTIONS = (READ, SAVE, IMAGE_READ, BEGIN, APPEND, FINISH, ABORT)
MAX_BYTES = 8 << 20
CHUNK_BYTES = 32 << 10
UPLOAD_SECONDS = 300
MAX_UPLOADS = 8


def browser_routes(allowed: list[str]) -> list[dict]:
    """仅在 Observer 拥有完整外观动作许可时登记设置和上传入口。"""
    if not set(ACTIONS).issubset(allowed):
        return []
    return [
        {"method": "GET", "path": HTTP_ROOT, "action": READ},
        {"method": "POST", "path": f"{HTTP_ROOT}/save", "action": SAVE},
        {"method": "POST", "path": f"{HTTP_ROOT}/image", "action": IMAGE_READ},
        {"method": "POST", "path": f"{HTTP_ROOT}/discard", "action": ABORT},
        {
            "method": "POST",
            "path": f"{HTTP_ROOT}/upload",
            "action": BEGIN,
            "upload": {
                "append": APPEND,
                "finish": FINISH,
                "abort": ABORT,
                "max_bytes": MAX_BYTES,
            },
        },
    ]


@dataclass(slots=True)
class Upload:
    """短期上传缓冲及其校验结果。"""

    filename: str
    expiry: asyncio.TimerHandle
    content: bytearray = field(default_factory=bytearray)
    image: tuple[str, int, int] | None = None


class Appearance:
    """在 Subject 数据库维护一份实例外观和当前背景图。"""

    def __init__(self, db: sqlite3.Connection) -> None:
        self._db = db
        self._uploads: dict[str, Upload] = {}

    def handlers(self) -> dict:
        """返回外观的浏览器动作表。"""
        return unique_handlers(
            (
                "Appearance",
                zip(
                    ACTIONS,
                    (
                        self.read,
                        self.save,
                        self.read_image,
                        self.begin,
                        self.append,
                        self.finish,
                        self.abort,
                    ),
                    strict=True,
                ),
            )
        )

    def close(self) -> None:
        """释放实例退出时尚未保存的上传。"""
        for upload_id in tuple(self._uploads):
            self._discard(upload_id)

    def read(self) -> dict:
        """返回实例偏好和当前图片的元数据。"""
        row = dict(
            self._db.execute(
                """SELECT revision, mode, text_scale, transparency, image_id, filename, mime,
                width, height, length(content) AS size
                FROM instance_appearance WHERE singleton = 1"""
            ).fetchone()
        )
        image = {
            key: row.pop(key) for key in ("image_id", "filename", "mime", "width", "height", "size")
        }
        return {**row, "image": image if image["image_id"] else None}

    def save(
        self,
        *,
        expected_revision: int,
        mode: str,
        text_scale: int,
        transparency: int,
        image_id: str | None = None,
        replace_image: bool = False,
    ) -> Write:
        """在一次事务内替换偏好和图片，冲突时返回当前版本。"""
        revision_number(expected_revision)
        if (
            mode not in ("system", "light", "dark")
            or type(text_scale) is not int
            or text_scale not in (90, 100, 110, 125)
            or type(transparency) is not int
            or not 0 <= transparency <= 100
            or type(replace_image) is not bool
            or (image_id is not None and not replace_image)
        ):
            raise SubjectError("INVALID_ARGUMENT", "外观设置值无效")
        with transaction(self._db):
            current = self.read()
            if expected_revision != current["revision"]:
                return Write({"conflict": True, "appearance": current}, False)
            if replace_image:
                if image_id is None:
                    image = (None,) * 6
                else:
                    item = self._find(image_id)
                    if item.image is None:
                        raise SubjectError("INVALID_ARGUMENT", "背景图尚未上传完成")
                    image = (image_id, item.filename, *item.image, item.content)
                self._db.execute(
                    """UPDATE instance_appearance SET
                    image_id = ?, filename = ?, mime = ?, width = ?, height = ?, content = ?
                    WHERE singleton = 1""",
                    image,
                )
            self._db.execute(
                """UPDATE instance_appearance SET
                mode = ?, text_scale = ?, transparency = ?, revision = revision + 1
                WHERE singleton = 1""",
                (mode, text_scale, transparency),
            )
            saved = self.read()
        if image_id is not None:
            self._discard(image_id)
        return Write({"conflict": False, "appearance": saved}, True)

    def read_image(self, *, image_id: str, offset: int) -> dict:
        """只读取当前生效图片的一个有界分块。"""
        image = self.read()["image"]
        if image is None or image["image_id"] != resource_id(image_id):
            raise SubjectError("NOT_FOUND", "背景图已更换或移除")
        if type(offset) is not int or not 0 <= offset < image["size"]:
            raise SubjectError("INVALID_ARGUMENT", "背景图读取偏移无效")
        block = self._db.execute(
            "SELECT substr(content, ?, ?) FROM instance_appearance WHERE singleton = 1",
            (offset + 1, CHUNK_BYTES),
        ).fetchone()[0]
        end = offset + len(block)
        return {
            "image_id": image_id,
            "offset": offset,
            "next_offset": end if end < image["size"] else None,
            "data": base64.b64encode(block).decode("ascii"),
        }

    def _expires(self, upload_id: str) -> asyncio.TimerHandle:
        return asyncio.get_running_loop().call_later(UPLOAD_SECONDS, self._discard, upload_id)

    def _find(self, upload_id: str) -> Upload:
        item = self._uploads.get(resource_id(upload_id))
        if item is None:
            raise SubjectError("NOT_FOUND", "背景图上传已过期")
        return item

    def _discard(self, upload_id: str) -> bool:
        item = self._uploads.pop(upload_id, None)
        if item is None:
            return False
        item.expiry.cancel()
        return True

    def begin(self, *, filename: str) -> Write:
        """创建有时限且有容量上限的背景上传缓冲。"""
        filename = text(filename, 1024)
        if filename in {".", ".."} or any(char in "/\\" or ord(char) < 32 for char in filename):
            raise SubjectError("INVALID_ARGUMENT", "背景图文件名无效")
        if len(self._uploads) >= MAX_UPLOADS:
            raise SubjectError("BUSY", "并行背景图上传已达上限")
        upload_id = uuid4().hex
        self._uploads[upload_id] = Upload(filename, self._expires(upload_id))
        return Write({"upload_id": upload_id}, True)

    def append(self, *, upload_id: str, data: str) -> Write:
        """验证并接收 Observer 转发的图片分块。"""
        item = self._find(upload_id)
        if (
            item.image is not None
            or not isinstance(data, str)
            or len(data) > 4 * ((CHUNK_BYTES + 2) // 3)
        ):
            raise SubjectError("INVALID_ARGUMENT", "背景图分块无效")
        try:
            block = base64.b64decode(data, validate=True)
        except ValueError as exc:
            raise SubjectError("INVALID_ARGUMENT", "背景图分块编码无效") from exc
        if not 0 < len(block) <= CHUNK_BYTES:
            raise SubjectError("INVALID_ARGUMENT", "背景图分块无效")
        if len(item.content) + len(block) > MAX_BYTES:
            raise SubjectError("TOO_LARGE", "背景图不能超过 8 MiB")
        item.content.extend(block)
        item.expiry.cancel()
        item.expiry = self._expires(upload_id)
        return Write({"size": len(item.content)}, True)

    def finish(self, *, upload_id: str) -> Write:
        """核验图片容器，将缓冲留给后续保存操作。"""
        item = self._find(upload_id)
        try:
            item.image = image_format(item.content)
        except SubjectError:
            self._discard(upload_id)
            raise
        return Write({"image_id": upload_id}, True)

    def abort(self, *, upload_id: str) -> Write:
        """舍弃未保存的上传，重复取消无副作用。"""
        return Write({}, self._discard(resource_id(upload_id)))
