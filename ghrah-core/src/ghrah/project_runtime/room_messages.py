"""兼容旧导入路径：Room 消息受理、读取与人工输入已分层迁移。"""

from ghrah.bootstrap.room_provider import RoomProvider
from ghrah.entity.messages import (
    ROOM_ACTIONS as ACTIONS,
)
from ghrah.entity.messages import (
    ROOM_APPEND as APPEND,
)
from ghrah.entity.messages import (
    ROOM_ARCHIVE as ARCHIVE,
)
from ghrah.entity.messages import (
    ROOM_CHECK as CHECK,
)
from ghrah.entity.messages import (
    ROOM_INPUT_KINDS as INPUT_KINDS,
)
from ghrah.entity.messages import (
    ROOM_READ as READ,
)
from ghrah.entity.messages import (
    ROOM_RESPOND as RESPOND,
)
from ghrah.service.agents.views import PAGE_SIZE, history_before
from ghrah.service.messages.room_views import (
    PAGE_BYTES,
    encode_room_payload,
    turn_detail_wire,
    turn_page,
    turn_summary,
)
from ghrah.service.messages.rooms import DETAIL_BYTES, SENDER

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
