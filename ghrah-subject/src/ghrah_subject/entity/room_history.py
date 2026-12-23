"""Room 历史三种读法的公开结构。摘要也可出现在超出单页预算的普通页。"""

from dataclasses import dataclass, field
from typing import Literal

from .common import QueryResult


@dataclass(frozen=True, slots=True)
class DeliveryDetail:
    agent_id: str
    delivery_id: str
    offset: int
    version: str | None = None


@dataclass(frozen=True, slots=True)
class TurnDetail:
    agent_id: str
    turn_id: str
    offset: int
    version: str | None = None


@dataclass(frozen=True, slots=True)
class RoomChatReadInputDTO:
    project_id: str
    room_id: str
    before: str | None = None
    summary: bool = False
    detail: DeliveryDetail | TurnDetail | None = None


@dataclass(frozen=True, slots=True)
class DetailBlock:
    version: str
    offset: int
    next_offset: int | None
    data: str


@dataclass(frozen=True, slots=True)
class TextBlock:
    type: Literal["text"]
    text: str


@dataclass(frozen=True, slots=True)
class AttachmentBlock:
    type: Literal["image", "file"]
    attachment_id: str


@dataclass(frozen=True, slots=True)
class ToolTarget:
    package: str
    version: str
    member: str


@dataclass(frozen=True, slots=True)
class ToolStatus:
    call_id: str
    name: str
    state: str
    error: str | None
    target_ref: ToolTarget | None = field(default=None, metadata={"omit_none": True})


@dataclass(frozen=True, slots=True)
class Option:
    label: str
    value: str
    description: str | None = field(default=None, metadata={"omit_none": True})


@dataclass(frozen=True, slots=True)
class Question:
    id: str
    kind: Literal["text", "choice"]
    prompt: str
    options: tuple[Option, ...] | None = field(default=None, metadata={"omit_none": True})
    multiple: bool | None = field(default=None, metadata={"omit_none": True})
    allow_other: bool | None = field(default=None, metadata={"omit_none": True})


@dataclass(frozen=True, slots=True)
class Ask:
    request_id: str
    expires_at: int
    questions: tuple[Question, ...]


@dataclass(frozen=True, slots=True, kw_only=True)
class Approval:
    request_id: str
    expires_at: int
    request_reason: str | None = field(default=None, metadata={"omit_none": True})
    reason: str | None = field(default=None, metadata={"omit_none": True})


@dataclass(frozen=True, slots=True)
class OperationApproval(Approval):
    kind: Literal["operation_request"]
    principal: str
    operation: str
    effects: tuple[str, ...]
    target: str
    impact: str


@dataclass(frozen=True, slots=True)
class WriteApproval(Approval):
    kind: Literal["workspace_write"]
    file_path: str
    bytes: int
    overwrite: bool
    preview: str
    truncated: bool


@dataclass(frozen=True, slots=True)
class ShellApproval(Approval):
    kind: Literal["workspace_shell"]
    command: str
    cwd: str
    read_roots: tuple[str, ...]
    write_roots: tuple[str, ...]
    timeout_ms: int


@dataclass(frozen=True, slots=True)
class Reply:
    message_id: str
    text: str


@dataclass(frozen=True, slots=True)
class TurnStatus:
    turn_id: str | None
    delivery_id: str
    agent_id: str
    branch_id: str
    instance_id: str | None
    generation: int
    purpose: str
    target_turn_id: str | None
    iteration: int | None
    position: int | None
    state: str
    pause_mode: str | None
    error: str | None


@dataclass(frozen=True, slots=True)
class TurnMessage(TurnStatus):
    sequence: str
    message_id: str
    client_request_id: str | None
    text: str
    submitted_at: str | None
    started_at: str | None
    finished_at: str | None
    reply: Reply | None


@dataclass(frozen=True, slots=True)
class TurnSummary(TurnMessage):
    room_id: str
    agent_name: str
    detail_pending: Literal[True]


@dataclass(frozen=True, slots=True)
class TurnData(TurnMessage):
    sender_branch_id: str | None
    sender_turn_id: str | None
    blocks: tuple[TextBlock | AttachmentBlock, ...]


@dataclass(frozen=True, slots=True)
class HistoryTurn(TurnData):
    room_id: str
    agent_name: str
    tool_calls: tuple[ToolStatus, ...] | None = field(default=None, metadata={"omit_none": True})
    human_input: Ask | WriteApproval | ShellApproval | OperationApproval | None = field(
        default=None, metadata={"omit_none": True}
    )


@dataclass(frozen=True, slots=True)
class Transcript:
    turns: tuple[HistoryTurn | TurnSummary, ...]
    next_before: str | None
    archive_through: str


@dataclass(frozen=True, slots=True)
class Page:
    project_id: str
    room_id: str
    title: str
    read_only: bool
    attachments_enabled: bool
    human_input_enabled: bool
    next_before: str | None
    archive_through: str


@dataclass(frozen=True, slots=True)
class HistoryPage(Page):
    turns: tuple[HistoryTurn | TurnSummary, ...]


@dataclass(frozen=True, slots=True)
class SummaryPage(Page):
    turns: tuple[TurnSummary, ...]


@dataclass(frozen=True, slots=True)
class RoomChatReadOutputDTO(QueryResult):
    value: HistoryPage | SummaryPage | DetailBlock
