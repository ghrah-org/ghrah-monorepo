"""Core 的受信 Room 文本受理与轮次读取端口。"""

from inspect import signature

from ghrah.chat.content import block_text, content_blocks
from ghrah.communication.records import DeliveryTarget, RoomAddress, TurnRecord
from ghrah.communication.submission import Submission
from ghrah.core import Core
from ghrah.errors import CoreError
from ghrah_kernel.payloads import encode_payload
from ghrah_kernel.provider import ProviderResult

SCHEME = "project-room-messages"
CONTRACT = "ghrah.project-room-messages/v1"
APPEND = "room_message_append"
READ = "room_transcript_read"
ACTIONS = (APPEND, READ)
PAGE_SIZE = 20
PAGE_BYTES = 36_000
SENDER = "project-room-viewer"


def _turn(turn: TurnRecord) -> dict:
    delivery, message = turn.delivery, turn.message
    reply = turn.reply
    return {
        "sequence": str(delivery.sequence),
        "turn_id": turn.turn_id,
        "message_id": message.message_id,
        "client_request_id": message.client_request_id,
        "text": message.text,
        "blocks": [block.wire() for block in message.blocks],
        "delivery_id": delivery.delivery_id,
        "agent_id": delivery.agent_id,
        "session_id": delivery.session_id,
        "state": delivery.state.value,
        "error": delivery.error,
        "submitted_at": delivery.submitted_at,
        "started_at": delivery.started_at,
        "finished_at": delivery.finished_at,
        "reply": {"message_id": reply.message_id, "text": reply.text} if reply else None,
    }


def history_before(before: str | None) -> int | None:
    """把线上的十进制游标转换为持久轮次顺序。"""
    if before is None:
        return None
    if (
        not isinstance(before, str)
        or not before.isascii()
        or not before.isdecimal()
        or not 1 <= len(before) <= 19
    ):
        raise CoreError("INVALID_ARGUMENT", "轮次历史游标无效")
    return int(before)


def turn_page(rows: tuple[TurnRecord, ...]) -> ProviderResult:
    """返回按时间正序的一页轮次，并限制返回体积。"""
    page = []
    remaining = PAGE_BYTES
    for row in rows:
        item = _turn(row)
        size = len(encode_payload(item))
        if len(page) == PAGE_SIZE or size > remaining:
            break
        page.append(item)
        remaining -= size
    if rows and not page:
        raise CoreError("RECORD_TOO_LARGE", "单条轮次超过读面预算")
    return ProviderResult(
        {
            "turns": page[::-1],
            "next_before": page[-1]["sequence"] if len(rows) > len(page) else None,
        },
        "NO_EFFECT",
    )


class RoomMessages:
    """将已授权的 Room 操作交给 Core Message 权威。"""

    def __init__(self, core: Core) -> None:
        self._messages = core.messages

    def invoke(self, action: str, arguments: dict) -> ProviderResult:
        """校验项目聊天请求形状并分发。"""
        handler = self.append if action == APPEND else self.read
        try:
            signature(handler).bind(**arguments)
        except TypeError as exc:
            raise CoreError("INVALID_ARGUMENT", "Room 消息请求参数无效") from exc
        return handler(**arguments)

    def append(
        self,
        *,
        project_id: str,
        room_id: str,
        agent_id: str,
        session_id: str,
        client_request_id: str,
        allow_new: bool,
        text: str = "",
        blocks: list | None = None,
    ) -> ProviderResult:
        """受理已核定的单收件人文本，或回放已提交的回执。"""
        if type(allow_new) is not bool:
            raise CoreError("INVALID_ARGUMENT", "Room 受理模式无效")
        payload = content_blocks(blocks) if blocks is not None else ()
        if blocks is not None and (not payload or text):
            raise CoreError("INVALID_ARGUMENT", "请提交文本或内容块")
        receipt = self._messages.accept_external_many(
            SENDER,
            (DeliveryTarget(agent_id, session_id),),
            Submission(client_request_id, block_text(payload) if payload else text, payload),
            room=RoomAddress(project_id, room_id),
            allow_new=allow_new,
        )
        return ProviderResult(
            {
                "created": receipt.created,
                "message_id": receipt.turns[0].message.message_id,
                "client_request_id": client_request_id,
                "deliveries": [
                    {
                        "delivery_id": turn.delivery.delivery_id,
                        "agent_id": turn.delivery.agent_id,
                        "session_id": turn.delivery.session_id,
                        "turn_id": turn.turn_id,
                        "state": turn.delivery.state.value,
                    }
                    for turn in receipt.turns
                ],
            },
            "EFFECT_OCCURRED" if receipt.created else "NO_EFFECT",
        )

    def read(self, *, project_id: str, room_id: str, before: str | None = None) -> ProviderResult:
        """按持久顺序读最近一页或更早一页，限制返回体积。"""
        return turn_page(
            self._messages.room_turns(
                RoomAddress(project_id, room_id), before=history_before(before), limit=PAGE_SIZE + 1
            )
        )
