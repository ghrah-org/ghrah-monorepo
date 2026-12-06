"""读取同一份 Message 事实，组装信箱和轮次视图。"""

import json
import sqlite3

from ghrah.chat.actor import Message
from ghrah.chat.content import content_blocks
from ghrah.communication.records import (
    DeliveryRecord,
    DeliveryState,
    DeliveryTarget,
    MessageKind,
    MessageRecord,
    RoomAddress,
    TurnRecord,
)
from ghrah.errors import CoreError

TURN_VIEW = """
SELECT d.*, t.turn_id, m.sender_id, m.sender_is_agent, m.sender_session_id,
       m.client_request_id, m.text, m.kind, m.project_id, m.room_id, m.blocks,
       r.message_id AS reply_id, r.text AS reply_text
FROM deliveries d
JOIN turns t ON t.delivery_id = d.delivery_id
JOIN messages m ON m.message_id = d.message_id
LEFT JOIN messages r ON r.message_id = d.reply_message_id
"""


def turn_record(row: sqlite3.Row) -> TurnRecord:
    """从一次一致性读取构造不可变轮次。"""
    room = RoomAddress(row["project_id"], row["room_id"]) if row["room_id"] is not None else None
    message = MessageRecord(
        row["message_id"],
        row["sender_id"],
        bool(row["sender_is_agent"]),
        row["sender_session_id"],
        row["client_request_id"],
        row["text"],
        MessageKind(row["kind"]),
        room=room,
        blocks=content_blocks(json.loads(row["blocks"])),
    )
    delivery = DeliveryRecord(
        row["sequence"],
        row["delivery_id"],
        row["agent_id"],
        row["session_id"],
        DeliveryState(row["state"]),
        row["instance_id"],
        row["error"],
        row["submitted_at"],
        row["started_at"],
        row["finished_at"],
    )
    reply = None
    if row["reply_id"] is not None:
        reply = MessageRecord(
            row["reply_id"],
            delivery.agent_id,
            True,
            delivery.session_id,
            None,
            row["reply_text"],
            MessageKind.RESPONSE,
            message.message_id,
            room,
        )
    return TurnRecord(row["turn_id"], message, delivery, reply)


def turn_context(db: sqlite3.Connection, turn: TurnRecord) -> tuple[Message, ...]:
    """读取同会话近期对话和适用于该消息来源的摘要。"""
    delivery, room = turn.delivery, turn.message.room
    scope = (room.project_id, room.room_id) if room else (None, None)
    checkpoint = db.execute(
        """SELECT through_sequence, summary FROM context_checkpoints
           WHERE session_id = ? AND project_id IS ? AND room_id IS ? AND through_sequence < ?""",
        (delivery.session_id, *scope, delivery.sequence),
    ).fetchone()
    covered = checkpoint["through_sequence"] if checkpoint else 0
    rows = db.execute(
        TURN_VIEW
        + """WHERE d.agent_id = ? AND d.session_id = ? AND d.sequence > ? AND d.sequence < ?
             AND d.state = 'completed' AND r.message_id IS NOT NULL
             AND (? = 0 OR (m.project_id IS ? AND m.room_id IS ?))
             ORDER BY d.sequence DESC LIMIT 16""",
        (delivery.agent_id, delivery.session_id, covered, delivery.sequence, covered, *scope),
    ).fetchall()
    prefix = (Message("user", "此前对话摘要：\n" + checkpoint["summary"]),) if checkpoint else ()
    return prefix + tuple(
        message
        for row in reversed(rows)
        for message in (turn_record(row).message.prompt(), Message("assistant", row["reply_text"]))
    )


def validate_page(after: int, limit: int) -> None:
    """限制一次信箱读取的行数并校验游标。"""
    if type(after) is not int or after < 0 or after > 2**63 - 1:
        raise CoreError("INVALID_ARGUMENT", "信箱游标无效")
    if type(limit) is not int or not 1 <= limit <= 100:
        raise CoreError("INVALID_ARGUMENT", "信箱分页条数无效")


def recent_turns(
    db: sqlite3.Connection,
    room: RoomAddress | None,
    before: int | None,
    limit: int,
    *,
    target: DeliveryTarget | None = None,
) -> tuple[TurnRecord, ...]:
    """从持久投递倒序读取 Room 或单一会话的轮次。"""
    validate_page(0 if before is None else before, limit)
    project_id, room_id = (room.project_id, room.room_id) if room else (None, None)
    query = (
        TURN_VIEW
        + """
        WHERE m.project_id IS ? AND m.room_id IS ? AND (? IS NULL OR d.sequence < ?)
    """
    )
    arguments = (project_id, room_id, before, before)
    if target is not None:
        query += " AND d.agent_id = ? AND d.session_id = ?"
        arguments += (target.agent_id, target.session_id)
    rows = db.execute(query + " ORDER BY d.sequence DESC LIMIT ?", (*arguments, limit))
    return tuple(turn_record(row) for row in rows)
