"""Room 历史的唯一读取入口。"""

from dataclasses import dataclass

from ...entity.common import CallContext
from ...entity.room_history import RoomChatReadInputDTO, RoomChatReadOutputDTO
from ...service.room_history.queries import RoomHistoryQueries
from ..actions import Action, implements


@dataclass(frozen=True, slots=True)
class RoomHistoryFacade:
    queries: RoomHistoryQueries

    @implements(Action.ROOM_CHAT_READ)
    async def read(self, ctx: CallContext, request: RoomChatReadInputDTO) -> RoomChatReadOutputDTO:
        """按项目和 Room 读取历史页、摘要或详情块。"""
        return await self.queries.read(ctx, request)
