"""已提交附件使用原主库，读取始终按项目、室和附件号限定。"""

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass

from ...entity.common import StorageError
from ...entity.room_attachments import Attachment, RoomState
from ...storage import transaction


@dataclass(frozen=True, slots=True)
class SQLiteAttachmentReader:
    db: sqlite3.Connection

    def describe(self, project_id: str, room_id: str, attachment_id: str) -> Attachment | None:
        """只投影公开元数据。"""
        try:
            row = self.db.execute(
                """SELECT attachment_id,filename,mime,size FROM room_attachments
                   WHERE project_id=? AND room_id=? AND attachment_id=?""",
                (project_id, room_id, attachment_id),
            ).fetchone()
        except sqlite3.Error as exc:
            raise StorageError("读取附件元数据失败") from exc
        return Attachment(*row) if row is not None else None

    def block(
        self, project_id: str, room_id: str, attachment_id: str, offset: int, count: int
    ) -> bytes:
        """在数据库内按字节截取，避免将整份附件带入查询服务。"""
        try:
            row = self.db.execute(
                """SELECT substr(content,?,?) FROM room_attachments
                   WHERE project_id=? AND room_id=? AND attachment_id=?""",
                (offset + 1, count, project_id, room_id, attachment_id),
            ).fetchone()
        except sqlite3.Error as exc:
            raise StorageError("读取附件分块失败") from exc
        if row is None or not isinstance(row[0], bytes):
            raise StorageError("附件内容不可用")
        return row[0]


def _state(db: sqlite3.Connection, project_id: str, room_id: str) -> RoomState | None:
    row = db.execute(
        """SELECT p.archived,r.archived FROM rooms r JOIN projects p USING(project_id)
           WHERE r.project_id=? AND r.room_id=?""",
        (project_id, room_id),
    ).fetchone()
    return RoomState(bool(row[0]), bool(row[1])) if row else None


@dataclass(frozen=True, slots=True)
class _Transaction:
    db: sqlite3.Connection

    def state(self, project_id: str, room_id: str) -> RoomState | None:
        """锁内重新定位原室。"""
        return _state(self.db, project_id, room_id)

    def insert(self, project_id: str, room_id: str, attachment: Attachment, content: bytes) -> None:
        """成品元数据与内容一次写入，拒绝静默丢失。"""
        result = self.db.execute(
            """INSERT INTO room_attachments
               (attachment_id,project_id,room_id,filename,mime,size,content)
               VALUES (?,?,?,?,?,?,?)""",
            (
                attachment.attachment_id,
                project_id,
                room_id,
                attachment.filename,
                attachment.mime,
                attachment.size,
                content,
            ),
        )
        if result.rowcount != 1:
            raise StorageError("附件未提交")


@dataclass(frozen=True, slots=True)
class SQLiteAttachmentWriter:
    db: sqlite3.Connection

    def state(self, project_id: str, room_id: str) -> RoomState | None:
        """临时上传期间不持有主库写事务。"""
        if self.db.in_transaction:
            raise StorageError("不能在其他事务中准备上传")
        try:
            return _state(self.db, project_id, room_id)
        except sqlite3.Error as exc:
            raise StorageError("读取 Room 归属失败") from exc

    @contextmanager
    def transaction(self) -> Iterator[_Transaction]:
        """沿用主库短写事务，提交失败时回滚。"""
        try:
            with transaction(self.db):
                yield _Transaction(self.db)
        except sqlite3.Error as exc:
            raise StorageError("提交 Room 附件失败") from exc
