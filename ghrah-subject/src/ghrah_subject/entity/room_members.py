"""成员页只公开身份、展示名、默认分支和两个独立的状态。"""

from dataclasses import dataclass

from .paging import PAGE_SIZE


@dataclass(frozen=True, slots=True)
class RoomMember:
    agent_id: str
    default_branch_id: str
    name: str
    active: bool
    archived: bool


@dataclass(frozen=True, slots=True)
class RoomMemberListInputDTO:
    project_id: str
    room_id: str
    cursor: str | None = None
    limit: int = PAGE_SIZE
    include_removed: bool = False


@dataclass(frozen=True, slots=True)
class RoomMemberListOutputDTO:
    items: tuple[RoomMember, ...]
    next_cursor: str | None
