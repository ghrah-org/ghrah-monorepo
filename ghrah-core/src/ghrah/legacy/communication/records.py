"""Message 领域公开的消息、投递与轮次事实。"""

from dataclasses import dataclass
from enum import StrEnum

from ghrah.legacy.agents.entity.branch_configuration import ConfigurationSnapshot
from ghrah.legacy.agents.entity.directory import AgentRun
from ghrah.legacy.agents.entity.turn_contracts import TurnToolPolicy
from ghrah.legacy.agents.entity.turn_state import PauseMode
from ghrah.legacy.chat.actor import Message
from ghrah.legacy.chat.content import ContentBlock
from ghrah.legacy.validation import identifier


class MessageKind(StrEnum):
    """区分请求、通知与回复，结算请求时保存关联回复。"""

    REQUEST = "request"
    NOTIFICATION = "notification"
    RESPONSE = "response"


class DeliveryState(StrEnum):
    """接收方处理一条消息的持久进度。"""

    PENDING = "pending"
    PROCESSING = "processing"
    PAUSED = "paused"
    RESUME_QUEUED = "resume_queued"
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
class BranchTarget:
    """一条投递的稳定目标，Core 核对分支是否属于该 Agent。"""

    agent_id: str
    branch_id: str


@dataclass(frozen=True, slots=True)
class MessageRecord:
    """消息的来源、原始文本和可选的回复引用。"""

    message_id: str
    sender_id: str
    sender_is_agent: bool
    client_request_id: str | None
    text: str
    kind: MessageKind
    reply_to: str | None = None
    room: RoomAddress | None = None
    blocks: tuple[ContentBlock, ...] = ()
    sender_branch_id: str | None = None
    sender_turn_id: str | None = None

    def prompt(self) -> Message:
        """保留 Room 作用域，向当前领取者投影输入。"""
        address = (self.room.project_id, self.room.room_id) if self.room else None
        return Message("user", self.text, self.blocks, address)


@dataclass(frozen=True, slots=True)
class DeliveryRecord:
    """一个分支的接收进度，保留最后领取实例和兼容会话引用。"""

    sequence: int
    delivery_id: str
    agent_id: str
    branch_id: str
    state: DeliveryState
    instance_id: str | None
    error: str | None
    submitted_at: str | None = None
    started_at: str | None = None
    finished_at: str | None = None
    execution_generation: int = 0
    exclusive: bool = True
    pause_mode: PauseMode | None = None
    purpose: str = "task"
    target_turn_id: str | None = None
    iteration: int | None = None
    position: int | None = None
    result_ref: str | None = None

    @property
    def control_state(self) -> str:
        """从当前投递和暂停意图读取产品所见的轮次状态。"""
        if self.state == DeliveryState.PROCESSING and self.pause_mode is not None:
            return "pausing"
        return self.state.value


@dataclass(frozen=True, slots=True)
class DeliveryView:
    """按投递查询原消息及可选的消费归属。"""

    turn_id: str | None
    message: MessageRecord
    delivery: DeliveryRecord
    reply: MessageRecord | None


@dataclass(frozen=True, slots=True)
class TurnRecord(DeliveryView):
    """已创建轮次及其唯一的触发投递。"""

    turn_id: str


@dataclass(frozen=True, slots=True)
class MessageReceipt:
    """持久受理结果与是否创建了新消息。"""

    item: DeliveryView
    created: bool


@dataclass(frozen=True, slots=True)
class MessageBatchReceipt:
    """同一消息各收件者的投递，顺序与首次受理时一致。"""

    message: MessageRecord
    deliveries: tuple[DeliveryView, ...]
    created: bool


@dataclass(frozen=True, slots=True)
class DeliveryClaim:
    """一次运行实例对指定轮次的领取回执。"""

    run: AgentRun
    turn: TurnRecord
    configuration: ConfigurationSnapshot
    checkpoint: str | None = None
    endpoint_revision: str | None = None
    tool_policy: TurnToolPolicy | None = None


@dataclass(frozen=True, slots=True)
class TurnControlCommand:
    """控制调用所持的目标、代次和请求编号。"""

    branch_id: str
    turn_id: str
    delivery_id: str
    generation: int
    request_id: str
    instance_id: str | None = None
