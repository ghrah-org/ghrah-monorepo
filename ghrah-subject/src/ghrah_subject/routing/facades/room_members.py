"""Room 成员查询与命令门面。"""

from dataclasses import dataclass

from ...entity.common import CallContext
from ...entity.room_members import (
    RoomMemberAddInputDTO,
    RoomMemberAddOutputDTO,
    RoomMemberListInputDTO,
    RoomMemberListOutputDTO,
    RoomMemberRemoveInputDTO,
    RoomMemberRemoveOutputDTO,
    RoomMemberSetDefaultBranchInputDTO,
    RoomMemberSetDefaultBranchOutputDTO,
)
from ...service.room_members.commands import RoomMemberCommands
from ...service.room_members.queries import RoomMemberQueries
from ..actions import Action, implements


@dataclass(frozen=True, slots=True)
class RoomMemberFacade:
    queries: RoomMemberQueries
    commands: RoomMemberCommands

    @implements(Action.ROOM_MEMBER_LIST)
    async def list(
        self, ctx: CallContext, request: RoomMemberListInputDTO
    ) -> RoomMemberListOutputDTO:
        """分页读取指定 Room 的成员。"""
        return self.queries.list(request)

    @implements(Action.ROOM_MEMBER_ADD)
    async def add(self, ctx: CallContext, request: RoomMemberAddInputDTO) -> RoomMemberAddOutputDTO:
        """加入项目 Agent，保存 Core 核定的投递分支。"""
        return await self.commands.add(request)

    @implements(Action.ROOM_MEMBER_REMOVE)
    async def remove(
        self, ctx: CallContext, request: RoomMemberRemoveInputDTO
    ) -> RoomMemberRemoveOutputDTO:
        """结束成员关系并保留历史引用。"""
        return self.commands.remove(request)

    @implements(Action.ROOM_MEMBER_SET_DEFAULT_BRANCH)
    async def set_default_branch(
        self, ctx: CallContext, request: RoomMemberSetDefaultBranchInputDTO
    ) -> RoomMemberSetDefaultBranchOutputDTO:
        """核定并切换活动成员的默认分支。"""
        return await self.commands.set_default_branch(ctx, request)
