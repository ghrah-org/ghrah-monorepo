"""Room 目录的公开投影及 Agent 详情所需的投递引用。"""

from dataclasses import dataclass, field

from .common import CommandResult
from .paging import PAGE_SIZE

PREVIEW_SIZE = 4


@dataclass(frozen=True, slots=True)
class MemberPreview:
    agent_id: str
    name: str


@dataclass(frozen=True, slots=True)
class MemberSummary:
    count: int
    preview: tuple[MemberPreview, ...]


@dataclass(frozen=True, slots=True)
class RoomRecord:
    room_id: str
    project_id: str
    name: str
    archived: bool
    revision: int


@dataclass(frozen=True, slots=True)
class RoomItem(RoomRecord):
    member_summary: MemberSummary | None = field(default=None, metadata={"omit_none": True})


@dataclass(frozen=True, slots=True)
class RoomListInputDTO:
    project_id: str
    cursor: str | None = None
    limit: int = PAGE_SIZE
    include_archived: bool = False
    include_member_summary: bool = False


@dataclass(frozen=True, slots=True)
class RoomListOutputDTO:
    items: tuple[RoomItem, ...]
    next_cursor: str | None


@dataclass(frozen=True, slots=True)
class RoomGetInputDTO:
    project_id: str
    room_id: str
    include_member_summary: bool = False


@dataclass(frozen=True, slots=True)
class RoomGetOutputDTO(RoomItem):
    """单室详情沿用目录项的公开字段。"""


@dataclass(frozen=True, slots=True)
class AgentRoomDelivery:
    """仅供原有投递和 Agent 详情使用，保留历史关系。"""

    room_id: str
    name: str
    archived: bool
    revision: int
    active: bool
    default_branch_id: str


@dataclass(frozen=True, slots=True)
class RoomCreateInputDTO:
    project_id: str
    request_id: str
    name: str


@dataclass(frozen=True, slots=True)
class RoomRevision:
    project_id: str
    room_id: str
    expected_revision: int


@dataclass(frozen=True, slots=True)
class RoomUpdateInputDTO(RoomRevision):
    name: str


@dataclass(frozen=True, slots=True)
class RoomArchiveInputDTO(RoomRevision):
    """归档的目标与前置修订。"""


@dataclass(frozen=True, slots=True)
class RoomRestoreInputDTO(RoomRevision):
    """恢复的目标与前置修订。"""


@dataclass(frozen=True, slots=True)
class RoomCreateOutputDTO(CommandResult):
    value: RoomRecord


@dataclass(frozen=True, slots=True)
class RoomUpdateOutputDTO(CommandResult):
    value: RoomRecord


@dataclass(frozen=True, slots=True)
class RoomArchiveOutputDTO(CommandResult):
    value: RoomRecord


@dataclass(frozen=True, slots=True)
class RoomRestoreOutputDTO(CommandResult):
    value: RoomRecord


@dataclass(frozen=True, slots=True)
class RoomReceipt:
    """已保存的规范化输入和首次公开快照。"""

    request: RoomCreateInputDTO
    value: RoomRecord
    canonical: bool = True
