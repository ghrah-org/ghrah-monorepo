"""兼容旧导入路径：Room 消息受理、读取与人工输入已分层迁移。"""

from bootstrap.room_provider import RoomProvider
from entity.messages import (
    ROOM_ACTIONS as ACTIONS,
)
from entity.messages import (
    ROOM_APPEND as APPEND,
)
from entity.messages import (
    ROOM_ARCHIVE as ARCHIVE,
)
from entity.messages import (
    ROOM_CHECK as CHECK,
)
from entity.messages import (
    ROOM_INPUT_KINDS as INPUT_KINDS,
)
from entity.messages import (
    ROOM_READ as READ,
)
from entity.messages import (
    ROOM_RESPOND as RESPOND,
)
from service.agents.views import PAGE_SIZE, history_before
from service.messages.room_views import (
    PAGE_BYTES,
    encode_room_payload,
    turn_detail_wire,
    turn_page,
    turn_summary,
)
from service.messages.rooms import DETAIL_BYTES, SENDER

__all__ = [
    "ACTIONS",
    "APPEND",
    "ARCHIVE",
    "CHECK",
    "DETAIL_BYTES",
    "INPUT_KINDS",
    "PAGE_BYTES",
    "PAGE_SIZE",
    "READ",
    "RESPOND",
    "SENDER",
    "RoomMessages",
    "encode_room_payload",
    "history_before",
    "turn_detail_wire",
    "turn_page",
    "turn_summary",
]


class RoomMessages(RoomProvider):
    """兼容旧名称的 Room 门面，行为委托给分层的 RoomProvider。"""
