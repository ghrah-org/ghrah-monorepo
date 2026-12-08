"""读取同一份 Message 事实，组装信箱和轮次视图。"""

import json
import sqlite3
from typing import TypedDict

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
from ghrah.persistence.action_chain_schema import ANCESTORS

TURN_VIEW = """
SELECT d.*, t.turn_id, m.sender_id, m.sender_is_agent, m.sender_session_id,
       m.sender_branch_id, m.sender_turn_id,
       m.client_request_id, m.text, m.kind, m.project_id, m.room_id, m.blocks,
       m.room_explicit_target, p.mode AS pause_mode,
       r.message_id AS reply_id, r.text AS reply_text, r.sender_turn_id AS reply_turn_id
FROM deliveries d
JOIN turns t ON t.delivery_id = d.delivery_id
JOIN messages m ON m.message_id = d.message_id
LEFT JOIN messages r ON r.message_id = d.reply_message_id
LEFT JOIN turn_pauses p ON p.delivery_id = d.delivery_id AND p.generation = d.execution_generation
"""


class RoomToolStatus(TypedDict):
    """Room 可以随原轮次回读的工具调用状态。"""

    call_id: str
    name: str
    state: str
    error: str | None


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
        sender_branch_id=row["sender_branch_id"],
        sender_turn_id=row["sender_turn_id"],
    )
    delivery = DeliveryRecord(
        row["sequence"],
        row["delivery_id"],
        row["agent_id"],
        row["session_id"],
        row["branch_id"],
        DeliveryState(row["state"]),
        row["instance_id"],
        row["error"],
        row["submitted_at"],
        row["started_at"],
        row["finished_at"],
        row["execution_generation"],
        bool(row["exclusive"]),
        row["pause_mode"],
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
            sender_branch_id=delivery.branch_id,
            sender_turn_id=row["reply_turn_id"],
        )
    return TurnRecord(row["turn_id"], message, delivery, reply)


def read_turn(db: sqlite3.Connection, agent_id: str, turn_id: str) -> TurnRecord:
    """按接收 Agent 读取指定轮次及控制状态。"""
    row = db.execute(
        TURN_VIEW + " WHERE d.agent_id = ? AND t.turn_id = ?", (agent_id, turn_id)
    ).fetchone()
    if row is None:
        raise CoreError("TURN_NOT_FOUND", "Agent 的消息轮次不存在")
    return turn_record(row)


def turn_context(
    db: sqlite3.Connection, turn: TurnRecord, *, before_claim: bool = False
) -> tuple[Message, ...]:
    """读取本轮起点之前的已完成对话，派生分支沿父边继承历史。"""
    delivery, room = turn.delivery, turn.message.room
    scope = (room.project_id, room.room_id) if room else (None, None)
    branch = db.execute(
        "SELECT name, head_node_id FROM action_chain_branches WHERE branch_id = ?",
        (delivery.branch_id,),
    ).fetchone()
    lineage, arguments = "", (delivery.branch_id,)
    visible = "d.branch_id = ?"
    if branch["name"] != "main":
        head = branch["head_node_id"]
        if not before_claim:
            (head,) = db.execute(
                "SELECT parent_node_id FROM action_chain_nodes "
                "WHERE turn_id = ? AND kind = 'turn_started'",
                (turn.turn_id,),
            ).fetchone()
        lineage, arguments = ANCESTORS, (head, delivery.session_id)
        # 旧库中早于 ActionChain 的轮次属于旧会话的主分支根。
        visible = """d.session_id = ? AND (
            t.turn_id IN (SELECT n.turn_id FROM ancestors a
                          JOIN action_chain_nodes n USING (node_id) WHERE n.kind = 'turn_completed')
            OR (d.branch_id = (SELECT branch_id FROM action_chain_branches
                               WHERE session_id = d.session_id AND name = 'main')
                AND NOT EXISTS (SELECT 1 FROM action_chain_nodes n
                                WHERE n.turn_id = t.turn_id AND n.kind = 'turn_started'))
        )"""
    candidates = (
        TURN_VIEW
        + f"""WHERE {visible} AND d.sequence < ? AND d.state = 'completed'
             AND r.message_id IS NOT NULL AND m.project_id IS ? AND m.room_id IS ?"""
    )
    params = (*arguments, delivery.sequence, *scope)
    checkpoint = db.execute(
        """SELECT through_sequence, summary FROM context_checkpoints
           WHERE session_id = ? AND project_id IS ? AND room_id IS ? AND through_sequence < ?""",
        (delivery.session_id, *scope, delivery.sequence),
    ).fetchone()
    if (
        checkpoint
        and lineage
        and not db.execute(
            lineage + candidates + " AND d.sequence = ?", (*params, checkpoint["through_sequence"])
        ).fetchone()
    ):
        checkpoint = None
    covered = checkpoint["through_sequence"] if checkpoint else 0
    rows = db.execute(
        lineage + candidates + " AND d.sequence > ? ORDER BY d.sequence DESC LIMIT 16",
        (*params, covered),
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


def room_tool_statuses(
    db: sqlite3.Connection, room: RoomAddress, turn_ids: tuple[str, ...]
) -> dict[str, list[RoomToolStatus]]:
    """按当前页轮次批量读取调用状态，保留模型批次顺序。"""
    if not turn_ids:
        return {}
    rows = db.execute(
        """SELECT c.turn_id, c.call_id, c.tool_name,
                  CASE WHEN effect.message_id IS NULL THEN c.error_code END AS error_code,
                  CASE
                    WHEN effect.message_id IS NOT NULL THEN 'completed'
                    WHEN c.error_code IN ('TOOL_INTERRUPTED', 'TOOL_EFFECT_UNKNOWN') THEN 'unknown'
                    WHEN c.error_code IS NOT NULL THEN 'failed'
                    WHEN c.state = 'returned' THEN 'completed'
                    WHEN c.state = 'running' THEN CASE
                        WHEN d.state = 'processing'
                         AND c.execution_generation = d.execution_generation THEN 'running'
                        ELSE 'unknown'
                    END
                    WHEN d.state IN ('completed', 'failed', 'interrupted') THEN 'skipped'
                    ELSE 'queued'
                  END AS display_state
           FROM json_each(?) page
           JOIN managed_tool_calls c ON c.turn_id = page.value
           JOIN turns t ON t.turn_id = c.turn_id
           JOIN deliveries d USING (delivery_id)
           JOIN messages m ON m.message_id = d.message_id
           LEFT JOIN managed_message_effects effect ON effect.turn_id = c.turn_id
                AND effect.model_step = c.model_step AND effect.position = c.position
           WHERE m.project_id = ? AND m.room_id = ?
           ORDER BY c.turn_id, c.model_step, c.position""",
        (json.dumps(turn_ids), room.project_id, room.room_id),
    )
    calls: dict[str, list[RoomToolStatus]] = {}
    for row in rows:
        calls.setdefault(row["turn_id"], []).append(
            {
                "call_id": row["call_id"],
                "name": row["tool_name"],
                "state": row["display_state"],
                "error": row["error_code"],
            }
        )
    return calls
