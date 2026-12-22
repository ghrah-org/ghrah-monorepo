"""消息域在中性层共享的动作名、边界常量与路由输入 DTO。"""

from dataclasses import dataclass

from ghrah.entity.common import DTO

MOUNT = "/scheme/message/default"
SEND = "message_send"
GET = "message_get"
SEND_FROM = "message_send_from"
GET_SENT = "message_get_sent"
COMMIT = "message_commit_managed"
READ_INPUT = "read_human_input"
RESPOND_INPUT = "respond_human_input"
ACTIONS = (SEND, GET, SEND_FROM, GET_SENT, COMMIT, READ_INPUT, RESPOND_INPUT)
MAX_TARGETS = 32

ROOM_APPEND = "room_message_append"
ROOM_READ = "room_transcript_read"
ROOM_RESPOND = "room_input_respond"
ROOM_CHECK = "room_branch_check"
ROOM_ARCHIVE = "room_history_archive"
ROOM_ACTIONS = (ROOM_APPEND, ROOM_READ, ROOM_CHECK, ROOM_ARCHIVE, ROOM_RESPOND)
ROOM_INPUT_ASK = "ask"
ROOM_INPUT_WORKSPACE_WRITE = "workspace_write"
ROOM_INPUT_WORKSPACE_SHELL = "workspace_shell"
ROOM_INPUT_KINDS = frozenset(
    {
        ROOM_INPUT_ASK,
        "operation_request",
        ROOM_INPUT_WORKSPACE_WRITE,
        ROOM_INPUT_WORKSPACE_SHELL,
    }
)


@dataclass(frozen=True, slots=True)
class MessageSendDTO(DTO):
    """发送消息动作的路由输入。"""

    targets: list[dict]
    client_request_id: str
    text: str = ""
    blocks: list | None = None
    kind: str = "request"
    purpose: str = "task"
    target_turn_id: str | None = None


@dataclass(frozen=True, slots=True)
class MessageGetDTO(DTO):
    """读取消息动作的路由输入。"""

    message_id: str | None = None
    turn_id: str | None = None
    delivery_id: str | None = None


@dataclass(frozen=True, slots=True)
class MessageSendFromDTO(DTO):
    """以指定来源身份发送消息动作的路由输入。"""

    agent_id: str
    instance_id: str
    target_agent_id: str
    branch_id: str
    request_id: str
    text: str
    kind: str = "request"
    purpose: str = "task"
    target_turn_id: str | None = None
    allow_new: bool = True


@dataclass(frozen=True, slots=True)
class MessageGetSentDTO(DTO):
    """读取已发送消息记录动作的路由输入。"""

    agent_id: str
    instance_id: str
    message_id: str


@dataclass(frozen=True, slots=True)
class MessageCommitManagedDTO(DTO):
    """提交受管消息效果动作的路由输入。"""

    address: dict
    arguments: dict


@dataclass(frozen=True, slots=True)
class RoomMessageAppendDTO(DTO):
    """向房间追加消息动作的路由输入。"""

    project_id: str
    room_id: str
    agent_id: str
    client_request_id: str
    allow_new: bool
    branch_id: str
    purpose: str = "task"
    target_turn_id: str | None = None
    text: str = ""
    blocks: list | None = None


@dataclass(frozen=True, slots=True)
class RoomTranscriptReadDTO(DTO):
    """读取房间对话记录动作的路由输入。"""

    project_id: str
    room_id: str
    before: str | None = None
    summary: bool = False
    detail: dict | None = None


@dataclass(frozen=True, slots=True)
class RoomBranchCheckDTO(DTO):
    """读取房间分支检查结果动作的路由输入。"""

    agent_id: str
    branch_id: str


@dataclass(frozen=True, slots=True)
class RoomHistoryArchiveDTO(DTO):
    """归档房间历史动作的路由输入。"""

    project_id: str
    room_id: str


@dataclass(frozen=True, slots=True)
class RoomInputRespondDTO(DTO):
    """提交房间人工输入响应动作的路由输入。"""

    project_id: str
    room_id: str
    agent_id: str
    request_id: str
    answers: list | dict | None
    kind: str = "ask"


@dataclass(frozen=True, slots=True)
class RoomModelAttachmentDTO(DTO):
    """读取模型请求引用的房间附件动作的路由输入。"""

    token: str
    attachment_id: str
    offset: int
