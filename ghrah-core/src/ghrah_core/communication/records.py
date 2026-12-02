"""Message 领域公开的消息、投递与轮次事实。"""

from dataclasses import dataclass
from enum import StrEnum

from ghrah_core.agents.directory import AgentRun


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
class DeliveryClaim:
    """一次运行实例对指定轮次的领取回执。"""

    run: AgentRun
    turn: TurnRecord
