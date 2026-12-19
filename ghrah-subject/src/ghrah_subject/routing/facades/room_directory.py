"""Room 目录查询门面。"""

from dataclasses import dataclass

from ...entity.common import CallContext
from ...entity.room_directory import (
    RoomGetInputDTO,
    RoomGetOutputDTO,
    RoomListInputDTO,
    RoomListOutputDTO,
)
from ...service.room_directory.queries import RoomDirectoryQueries
from ..actions import Action, implements


@dataclass(frozen=True, slots=True)
class RoomDirectoryFacade:
    queries: RoomDirectoryQueries

    @implements(Action.ROOM_LIST)
    async def list(self, ctx: CallContext, request: RoomListInputDTO) -> RoomListOutputDTO:
        """分页读取项目的 Room 目录。"""
        return self.queries.list(request)

    @implements(Action.ROOM_GET)
    async def get(self, ctx: CallContext, request: RoomGetInputDTO) -> RoomGetOutputDTO:
        """读取项目下的 Room 详情。"""
        return self.queries.get(request)
