"""成员目录只依赖项目限定的成员页。"""

from typing import Protocol

from ...entity.room_members import RoomMember


class RoomMemberReader(Protocol):
    def members(
        self, project_id: str, room_id: str, after: str, count: int, include_removed: bool
    ) -> tuple[RoomMember, ...] | None:
        """返回未进入删除流程的成员，指定项目下无此室时返回 None。"""
        ...
