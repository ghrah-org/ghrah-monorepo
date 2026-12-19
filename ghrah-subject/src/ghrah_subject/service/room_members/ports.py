"""成员页、入室资格、条件写入和内部清退的窄接口。"""

from contextlib import AbstractContextManager
from typing import Protocol

from ...entity.common import CallContext
from ...entity.room_members import MemberKey, MemberRevision, Membership, MemberState, RoomMember


class MemberStateReader(Protocol):
    def state(self, key: MemberKey) -> MemberState | None:
        """读取同一时点的室、Agent 与成员引用。"""
        ...


class RoomMemberReader(MemberStateReader, Protocol):
    def members(
        self, project_id: str, room_id: str, after: str, count: int, include_removed: bool
    ) -> tuple[RoomMember, ...] | None:
        """返回未进入删除流程的成员，指定项目下无此室时返回 None。"""
        ...


class MemberBranches(Protocol):
    async def read_branch(self, agent_id: str, branch_id: str | None) -> str:
        """在 Agent 管理入口读取可写分支及链头。"""
        ...

    async def check_branch(self, ctx: CallContext, agent_id: str, branch_id: str) -> None:
        """在消息入口核对指定分支和链头，沿用请求截止时间。"""
        ...


class MemberTransaction(MemberStateReader, Protocol):
    def change(
        self, request: MemberRevision, previous: Membership | None, member: Membership
    ) -> None:
        """条件保存关系并推进一次 Room 修订，任何落空均失败。"""
        ...


class MemberWriter(MemberStateReader, Protocol):
    def transaction(self) -> AbstractContextManager[MemberTransaction]:
        """开启独立的短写事务，供远程核定后复查和写入。"""
        ...


class RetirementTransaction(Protocol):
    def pending(self, project_id: str, agent_id: str) -> bool:
        """复核当前项目、Agent 与未完成删除意图。"""
        ...

    def deactivate(self, project_id: str, agent_id: str) -> None:
        """在调用者已有事务中停用该 Agent 的活动关系并逐室推进修订。"""
        ...
