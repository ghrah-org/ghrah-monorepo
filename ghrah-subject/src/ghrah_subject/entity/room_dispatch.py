"""单目标聊天的公开契约、原投递地址与远端效果证据。"""

from dataclasses import dataclass
from typing import Literal

from .common import SubjectError
from .room_history import AttachmentBlock, TextBlock
from .room_members import MemberKey

type Effect = Literal["NO_EFFECT", "UNKNOWN", "EFFECT_OCCURRED"]
type Purpose = Literal["task", "supplement", "targeted"]


@dataclass(frozen=True, slots=True)
class RoomChatSendInputDTO(MemberKey):
    client_request_id: str
    branch_id: str | None = None
    text: str = ""
    blocks: tuple[TextBlock | AttachmentBlock, ...] | None = None
    purpose: Purpose = "task"
    target_turn_id: str | None = None


@dataclass(frozen=True, slots=True)
class RoomChatArchiveInputDTO:
    project_id: str
    room_id: str


@dataclass(frozen=True, slots=True)
class TextAnswer:
    id: str
    text: str


@dataclass(frozen=True, slots=True)
class ChoiceAnswer:
    id: str
    selected: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class ChoiceWithOther(ChoiceAnswer):
    other: str


@dataclass(frozen=True, slots=True)
class ApprovalAnswer:
    approve: bool


@dataclass(frozen=True, slots=True)
class ApprovalWithReason(ApprovalAnswer):
    reason: str


@dataclass(frozen=True, slots=True)
class RoomHumanInputRespondInputDTO(MemberKey):
    request_id: str
    answers: (
        tuple[TextAnswer | ChoiceWithOther | ChoiceAnswer, ...]
        | ApprovalWithReason
        | ApprovalAnswer
        | None
    )
    kind: Literal["ask", "workspace_write", "workspace_shell", "operation_request"] = "ask"


@dataclass(frozen=True, slots=True)
class Delivery:
    sequence: str
    purpose: Purpose
    target_turn_id: str | None
    iteration: int | None
    position: int | None
    error: str | None
    delivery_id: str
    agent_id: str
    branch_id: str
    turn_id: str | None
    state: str


@dataclass(frozen=True, slots=True)
class BranchHead:
    branch_id: str
    head_node_id: str | None


@dataclass(frozen=True, slots=True)
class SendReceipt:
    created: bool
    message_id: str
    client_request_id: str
    deliveries: tuple[Delivery]
    branch_head: BranchHead


@dataclass(frozen=True, slots=True)
class AnswerReceipt:
    request_id: str
    status: Literal["responded", "cancelled", "expired", "orphaned"]


@dataclass(frozen=True, slots=True)
class ArchiveReceipt:
    changed: bool


@dataclass(frozen=True, slots=True)
class ChatResult:
    value: object
    effect: Effect


@dataclass(frozen=True, slots=True)
class RoomChatSendOutputDTO(ChatResult):
    value: SendReceipt


@dataclass(frozen=True, slots=True)
class RoomChatArchiveOutputDTO(ChatResult):
    value: ArchiveReceipt


@dataclass(frozen=True, slots=True)
class RoomHumanInputRespondOutputDTO(ChatResult):
    value: AnswerReceipt


class ChatError(SubjectError):
    """保留 Core 调用证据，不能用本地确认的行数推断远端效果。"""

    def __init__(self, code: str, message: str, effect: Effect = "UNKNOWN") -> None:
        super().__init__(code, message)
        self.effect = effect


@dataclass(frozen=True, slots=True)
class Address(MemberKey):
    client_request_id: str
    branch_id: str
    explicit: bool


@dataclass(frozen=True, slots=True)
class Reservation:
    address: Address
    fresh: bool
    allow_new: bool
