"""同一数据库连接上的 Room 查询装配。"""

import sqlite3
from dataclasses import dataclass

from ..adapters.persistence.attachments import SQLiteAttachmentReader
from ..adapters.persistence.room_history import SQLiteHistoryReader
from ..adapters.persistence.room_reader import SQLiteRoomReader
from ..service.room_attachments.queries import RoomAttachmentQueries
from ..service.room_directory.queries import RoomDirectoryQueries
from ..service.room_history.queries import TurnOrigins
from ..service.room_members.queries import RoomMemberQueries


@dataclass(frozen=True, slots=True)
class RoomQueries:
    directory: RoomDirectoryQueries
    members: RoomMemberQueries
    attachments: RoomAttachmentQueries
    origins: TurnOrigins


def room_queries(db: sqlite3.Connection) -> RoomQueries:
    """让门面和过渡期的内部读取共用一个只读适配器。"""
    reader = SQLiteRoomReader(db)
    return RoomQueries(
        RoomDirectoryQueries(reader),
        RoomMemberQueries(reader),
        RoomAttachmentQueries(SQLiteAttachmentReader(db)),
        TurnOrigins(SQLiteHistoryReader(db)),
    )
