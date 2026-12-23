"""Room 聊天三个写动作的唯一门面。"""

from dataclasses import dataclass

from ...entity import room_dispatch as dto
from ...entity.common import CallContext
from ...service.room_dispatch.chat import RoomChatCommands
from ..actions import Action, implements


@dataclass(frozen=True, slots=True)
class RoomChatFacade:
    commands: RoomChatCommands

    @implements(Action.ROOM_CHAT_SEND)
    async def send(
        self, ctx: CallContext, request: dto.RoomChatSendInputDTO
    ) -> dto.RoomChatSendOutputDTO:
        """向原室的一个成员投递文本或内容块。"""
        return await self.commands.send(ctx, request)

    @implements(Action.ROOM_HUMAN_INPUT_RESPOND)
    async def respond(
        self, ctx: CallContext, request: dto.RoomHumanInputRespondInputDTO
    ) -> dto.RoomHumanInputRespondOutputDTO:
        """答复原室的等待请求。"""
        return await self.commands.respond(ctx, request)

    @implements(Action.ROOM_CHAT_ARCHIVE_HISTORY)
    async def archive_history(
        self, ctx: CallContext, request: dto.RoomChatArchiveInputDTO
    ) -> dto.RoomChatArchiveOutputDTO:
        """归档原室已完成的早期消息。"""
        return await self.commands.archive(ctx, request)
