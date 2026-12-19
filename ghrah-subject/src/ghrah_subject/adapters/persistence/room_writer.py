"""Room 写事务与原 requests 表的编解码。"""

import json
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, fields

from ...entity.common import StorageError
from ...entity.identifiers import resource_id
from ...entity.room_directory import RoomCreateInputDTO, RoomReceipt, RoomRecord
from ...projects import require_project
from ...serialization import encode, strict_decode
from ...storage import transaction


def _arguments(request: RoomCreateInputDTO) -> str:
    return json.dumps(
        {"project_id": request.project_id, "name": request.name},
        ensure_ascii=False,
        sort_keys=True,
    )


def _receipt(request_id: str, arguments: str, result: str) -> RoomReceipt:
    try:
        raw = json.loads(result)
        # 兼容旧版整行回执。只重建首次公开字段，不接受嵌套摘要或后来新增的列。
        value = strict_decode(RoomRecord, {f.name: raw[f.name] for f in fields(RoomRecord)})
        resource_id(value.room_id)
        resource_id(value.project_id)
        if value.archived or value.revision != 0:
            raise ValueError("创建回执不是初始状态")
        request = RoomCreateInputDTO(value.project_id, request_id, value.name)
        return RoomReceipt(request, value, _arguments(request) == arguments)
    except (KeyError, TypeError, ValueError, RecursionError) as exc:
        raise StorageError("Room 创建回执损坏") from exc


@dataclass(frozen=True, slots=True)
class _Transaction:
    db: sqlite3.Connection

    def receipt(self, principal: str, request_id: str) -> RoomReceipt | None:
        """按主体、动作、请求号读取首次事实。"""
        row = self.db.execute(
            """SELECT arguments, result FROM requests
               WHERE principal=? AND action='room_create' AND request_id=?""",
            (principal, request_id),
        ).fetchone()
        return _receipt(request_id, *row) if row is not None else None

    def project_archived(self, project_id: str) -> bool:
        """在持有写锁的连接上检查项目存在性及归档状态。"""
        return require_project(self.db, project_id)["archived"]

    def current(self, project_id: str, room_id: str) -> RoomRecord | None:
        """锁内按项目和室的组合身份读取当前公开字段。"""
        row = self.db.execute(
            """SELECT room_id, project_id, name, archived, revision FROM rooms
               WHERE project_id=? AND room_id=?""",
            (project_id, room_id),
        ).fetchone()
        return RoomRecord(row[0], row[1], row[2], bool(row[3]), row[4]) if row else None

    def insert(self, room: RoomRecord) -> None:
        """插入初始目录项，拒绝未生效的写入。"""
        inserted = self.db.execute(
            "INSERT INTO rooms(room_id, project_id, name, archived, revision) VALUES(?,?,?,?,?)",
            (room.room_id, room.project_id, room.name, room.archived, room.revision),
        )
        if inserted.rowcount != 1:
            raise StorageError("Room 创建未生效")

    def remember(self, principal: str, receipt: RoomReceipt) -> None:
        """首次公开字段沿用原编码，参数与回执同室记录一起提交。"""
        inserted = self.db.execute(
            """INSERT INTO requests(principal, action, request_id, arguments, result)
               VALUES(?, 'room_create', ?, ?, ?)""",
            (
                principal,
                receipt.request.request_id,
                _arguments(receipt.request),
                json.dumps(encode(receipt.value), ensure_ascii=False),
            ),
        )
        if inserted.rowcount != 1:
            raise StorageError("Room 创建回执未生效")

    def change(self, previous: RoomRecord, updated: RoomRecord) -> bool:
        """只修改对应列，项目归属和原修订都是写入前提。"""
        condition = (previous.project_id, previous.room_id, previous.revision)
        if previous.name != updated.name:
            result = self.db.execute(
                """UPDATE rooms SET name=?, revision=revision+1
                   WHERE project_id=? AND room_id=? AND revision=? AND archived=0""",
                (updated.name, *condition),
            )
        else:
            result = self.db.execute(
                """UPDATE rooms SET archived=?, revision=revision+1
                   WHERE project_id=? AND room_id=? AND revision=?""",
                (updated.archived, *condition),
            )
        return result.rowcount == 1


@dataclass(frozen=True, slots=True)
class SQLiteRoomWriter:
    db: sqlite3.Connection

    @contextmanager
    def transaction(self) -> Iterator[_Transaction]:
        """开始短写事务。提交前任何失败都由原主库事务管理器回滚。"""
        try:
            with transaction(self.db):
                yield _Transaction(self.db)
        except sqlite3.Error as exc:
            raise StorageError("Room 目录事务失败") from exc
