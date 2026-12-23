"""Room 目录门面，查询与命令分别注入。"""

from dataclasses import dataclass

from ...entity.common import CallContext
from ...entity.room_directory import (
    RoomArchiveInputDTO,
    RoomArchiveOutputDTO,
    RoomCreateInputDTO,
    RoomCreateOutputDTO,
    RoomGetInputDTO,
    RoomGetOutputDTO,
    RoomListInputDTO,
    RoomListOutputDTO,
    RoomRestoreInputDTO,
    RoomRestoreOutputDTO,
    RoomUpdateInputDTO,
    RoomUpdateOutputDTO,
)
from ...service.room_directory.commands import RoomDirectoryCommands
from ...service.room_directory.queries import RoomDirectoryQueries
from ..actions import Action, implements


@dataclass(frozen=True, slots=True)
class RoomDirectoryFacade:
    queries: RoomDirectoryQueries
    commands: RoomDirectoryCommands

    @implements(Action.ROOM_LIST)
    async def list(self, ctx: CallContext, request: RoomListInputDTO) -> RoomListOutputDTO:
        """分页读取项目的 Room 目录。"""
        return self.queries.list(request)

    @implements(Action.ROOM_GET)
    async def get(self, ctx: CallContext, request: RoomGetInputDTO) -> RoomGetOutputDTO:
        """读取项目下的 Room 详情。"""
        return self.queries.get(request)

    @implements(Action.ROOM_CREATE)
    async def create(self, ctx: CallContext, request: RoomCreateInputDTO) -> RoomCreateOutputDTO:
        """创建 Room 并返回首次快照。"""
        return self.commands.create(ctx.principal, request)

    @implements(Action.ROOM_UPDATE)
    async def update(self, ctx: CallContext, request: RoomUpdateInputDTO) -> RoomUpdateOutputDTO:
        """按修订修改 Room 名称。"""
        return self.commands.update(request)

    @implements(Action.ROOM_ARCHIVE)
    async def archive(self, ctx: CallContext, request: RoomArchiveInputDTO) -> RoomArchiveOutputDTO:
        """按修订归档 Room。"""
        return self.commands.archive(request)

    @implements(Action.ROOM_RESTORE)
    async def restore(self, ctx: CallContext, request: RoomRestoreInputDTO) -> RoomRestoreOutputDTO:
        """按修订恢复 Room。"""
        return self.commands.restore(request)
