"""过渡期的 Room 目录读取委托。"""

import sqlite3

from .bootstrap.room_queries import room_queries
from .entity.room_directory import RoomGetInputDTO, RoomListInputDTO
from .serialization import encode
from .service.room_directory.queries import RoomDirectoryQueries
from .validation import PAGE_SIZE


class Rooms:
    """原有内部读调用委托给只读服务。"""

    def __init__(
        self, db: sqlite3.Connection, directory: RoomDirectoryQueries | None = None
    ) -> None:
        self.directory = directory or room_queries(db).directory

    def list(
        self,
        *,
        project_id: str,
        cursor: str | None = None,
        limit: int = PAGE_SIZE,
        include_archived: bool = False,
        include_member_summary: bool = False,
    ) -> dict:
        """按项目分页列出 Room。"""
        return encode(
            self.directory.list(
                RoomListInputDTO(
                    project_id, cursor, limit, include_archived, include_member_summary
                )
            )
        )

    def get(self, *, project_id: str, room_id: str, include_member_summary: bool = False) -> dict:
        """将类型化详情转换为旧内部调用需要的字段。"""
        return encode(
            self.directory.get(RoomGetInputDTO(project_id, room_id, include_member_summary))
        )
