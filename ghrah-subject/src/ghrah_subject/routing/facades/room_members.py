"""Room 成员查询门面。"""

from dataclasses import dataclass

from ...entity.common import CallContext
from ...entity.room_members import RoomMemberListInputDTO, RoomMemberListOutputDTO
from ...service.room_members.queries import RoomMemberQueries
from ..actions import Action, implements


@dataclass(frozen=True, slots=True)
class RoomMemberFacade:
    queries: RoomMemberQueries

    @implements(Action.ROOM_MEMBER_LIST)
    async def list(
        self, ctx: CallContext, request: RoomMemberListInputDTO
    ) -> RoomMemberListOutputDTO:
        """分页读取指定 Room 的成员。"""
        return self.queries.list(request)
