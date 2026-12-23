"""Room 成员页、写入请求和核定成员资格所需的快照。"""

from dataclasses import dataclass
from typing import Literal

from .common import CommandResult, SubjectError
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


@dataclass(frozen=True, slots=True)
class MemberKey:
    project_id: str
    room_id: str
    agent_id: str


@dataclass(frozen=True, slots=True)
class MemberRevision(MemberKey):
    expected_revision: int


@dataclass(frozen=True, slots=True)
class RoomMemberAddInputDTO(MemberRevision):
    branch_id: str | None = None


@dataclass(frozen=True, slots=True)
class RoomMemberRemoveInputDTO(MemberRevision):
    """退出保留原分支，调用者不能另传分支。"""


@dataclass(frozen=True, slots=True)
class RoomMemberSetDefaultBranchInputDTO(MemberRevision):
    branch_id: str


@dataclass(frozen=True, slots=True)
class Membership:
    default_branch_id: str
    active: bool


@dataclass(frozen=True, slots=True)
class MemberState:
    """项目与室存在时的同一快照。Agent 未登记时 agent_archived 为 None。"""

    project_archived: bool
    room_archived: bool
    revision: int
    agent_archived: bool | None
    retiring: bool
    member: Membership | None


@dataclass(frozen=True, slots=True)
class MemberChange:
    room_id: str
    agent_id: str
    default_branch_id: str
    active: bool
    revision: int


@dataclass(frozen=True, slots=True)
class RoomMemberAddOutputDTO(CommandResult):
    value: MemberChange


@dataclass(frozen=True, slots=True)
class RoomMemberRemoveOutputDTO(CommandResult):
    value: MemberChange


@dataclass(frozen=True, slots=True)
class RoomMemberSetDefaultBranchOutputDTO(CommandResult):
    value: MemberChange


class BranchError(SubjectError):
    """分支核定失败时保留远端的交付证据。"""

    def __init__(
        self, code: str, message: str, effect: Literal["NO_EFFECT", "UNKNOWN", "EFFECT_OCCURRED"]
    ) -> None:
        super().__init__(code, message)
        self.effect = effect
