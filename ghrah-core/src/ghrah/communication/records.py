"""Message 领域公开的消息、投递与轮次事实。"""

from dataclasses import dataclass
from enum import StrEnum

from ghrah.agents.directory import AgentRun
from ghrah.chat.actor import Message
from ghrah.chat.content import ContentBlock
from ghrah.validation import identifier


class MessageKind(StrEnum):
    """区分请求、通知与回复，结算请求时保存关联回复。"""

    REQUEST = "request"
    NOTIFICATION = "notification"
    RESPONSE = "response"


class DeliveryState(StrEnum):
    """接收方处理一条消息的持久进度。"""

    PENDING = "pending"
    PROCESSING = "processing"
    COMPLETED = "completed"
    FAILED = "failed"
    INTERRUPTED = "interrupted"


@dataclass(frozen=True, slots=True)
class RoomAddress:
    """宿主确认的项目与 Room 作用域。"""

    project_id: str
    room_id: str

    def __post_init__(self) -> None:
        identifier(self.project_id, "项目标识")
        identifier(self.room_id, "Room 标识")


@dataclass(frozen=True, slots=True)
class DeliveryTarget:
    """一条投递的接收 Agent 与会话。"""

    agent_id: str
    session_id: str


@dataclass(frozen=True, slots=True)
class MessageRecord:
    """消息的来源、原始文本和可选的回复引用。"""

    message_id: str
    sender_id: str
    sender_is_agent: bool
    sender_session_id: str | None
    client_request_id: str | None
    text: str
    kind: MessageKind
    reply_to: str | None = None
    room: RoomAddress | None = None
    blocks: tuple[ContentBlock, ...] = ()

    def prompt(self) -> Message:
        """保留 Room 作用域，向当前领取者投影输入。"""
        address = (self.room.project_id, self.room.room_id) if self.room else None
        return Message("user", self.text, self.blocks, address)


@dataclass(frozen=True, slots=True)
class DeliveryRecord:
    """一个会话的接收进度，保留最后领取实例。"""

    sequence: int
    delivery_id: str
    agent_id: str
    session_id: str
    state: DeliveryState
    instance_id: str | None
    error: str | None
    submitted_at: str | None = None
    started_at: str | None = None
    finished_at: str | None = None


@dataclass(frozen=True, slots=True)
class TurnRecord:
    """同一轮的受理消息、接收进度和已提交回复。"""

    turn_id: str
    message: MessageRecord
    delivery: DeliveryRecord
    reply: MessageRecord | None


@dataclass(frozen=True, slots=True)
class MessageReceipt:
    """持久受理结果与是否创建了新消息。"""

    turn: TurnRecord
    created: bool


@dataclass(frozen=True, slots=True)
class MessageBatchReceipt:
    """同一消息各收件者的轮次，顺序与首次受理时一致。"""

    turns: tuple[TurnRecord, ...]
    created: bool


@dataclass(frozen=True, slots=True)
class DeliveryClaim:
    """一次运行实例对指定轮次的领取回执。"""

    run: AgentRun
    turn: TurnRecord
