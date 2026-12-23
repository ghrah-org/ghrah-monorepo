"""Room 附件门面。成品读取和上传生命周期分别注入。"""

from dataclasses import dataclass

from ...entity import room_attachments as dto
from ...entity.common import CallContext
from ...service.room_attachments.commands import RoomAttachmentCommands
from ...service.room_attachments.queries import RoomAttachmentQueries
from ..actions import Action, implements


@dataclass(frozen=True, slots=True)
class RoomAttachmentFacade:
    queries: RoomAttachmentQueries
    commands: RoomAttachmentCommands

    @implements(Action.ROOM_ATTACHMENT_READ)
    async def read(
        self, ctx: CallContext, request: dto.RoomAttachmentReadInputDTO
    ) -> dto.RoomAttachmentReadOutputDTO:
        """按原项目、Room 与附件编号读取元数据或成品分块。"""
        return dto.RoomAttachmentReadOutputDTO(self.queries.read(request))

    @implements(Action.ROOM_ATTACHMENT_RESERVE)
    async def reserve(
        self, ctx: CallContext, request: dto.RoomAttachmentReserveInputDTO
    ) -> dto.RoomAttachmentReserveOutputDTO:
        """为可写 Room 预留上传令牌。"""
        return self.commands.reserve(request)

    @implements(Action.ROOM_ATTACHMENT_BEGIN)
    async def begin(
        self, ctx: CallContext, request: dto.RoomAttachmentBeginInputDTO
    ) -> dto.RoomAttachmentBeginOutputDTO:
        """以预留令牌和文件名开启临时上传。"""
        return self.commands.begin(request)

    @implements(Action.ROOM_ATTACHMENT_APPEND)
    async def append(
        self, ctx: CallContext, request: dto.RoomAttachmentAppendInputDTO
    ) -> dto.RoomAttachmentAppendOutputDTO:
        """向已开始的上传追加一个有界块。"""
        return self.commands.append(request)

    @implements(Action.ROOM_ATTACHMENT_FINISH)
    async def finish(
        self, ctx: CallContext, request: dto.RoomAttachmentFinishInputDTO
    ) -> dto.RoomAttachmentFinishOutputDTO:
        """核定原归属并原子提交附件。"""
        return self.commands.finish(request)

    @implements(Action.ROOM_ATTACHMENT_ABORT)
    async def abort(
        self, ctx: CallContext, request: dto.RoomAttachmentAbortInputDTO
    ) -> dto.RoomAttachmentAbortOutputDTO:
        """撤销未完成上传并释放临时文件。"""
        return self.commands.abort(request)
