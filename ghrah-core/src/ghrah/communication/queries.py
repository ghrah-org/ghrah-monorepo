"""读取同一份 Message 事实，组装信箱和轮次视图。"""

import json
import sqlite3
from typing import NotRequired, TypedDict

from ghrah.agents.branch_fork import visible_fork_history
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

_TURN_FIELDS = """
d.*, t.turn_id, m.sender_id, m.sender_is_agent, m.sender_session_id,
       m.sender_branch_id, m.sender_turn_id,
       m.client_request_id, m.text, m.kind, m.project_id, m.room_id, m.blocks,
       m.room_explicit_target, p.mode AS pause_mode,
       r.message_id AS reply_id, r.text AS reply_text, r.sender_turn_id AS reply_turn_id
"""
_TURN_JOINS = """
FROM deliveries d
JOIN turns t ON t.delivery_id = d.delivery_id
JOIN messages m ON m.message_id = d.message_id
LEFT JOIN messages r ON r.message_id = d.reply_message_id
LEFT JOIN turn_pauses p ON p.delivery_id = d.delivery_id AND p.generation = d.execution_generation
"""
TURN_VIEW = "SELECT " + _TURN_FIELDS + _TURN_JOINS

# 旧库中早于 ActionChain 的轮次属于旧会话的主分支根。
_VISIBLE_HISTORY = """d.session_id = ? AND (
    t.turn_id IN (SELECT n.turn_id FROM ancestors a
                  JOIN action_chain_nodes n USING (node_id) WHERE n.kind = 'turn_completed')
    OR (d.branch_id = (SELECT branch_id FROM action_chain_branches
                       WHERE session_id = d.session_id AND name = 'main')
        AND NOT EXISTS (SELECT 1 FROM action_chain_nodes n
                        WHERE n.turn_id = t.turn_id AND n.kind = 'turn_started'))
)"""


class RoomToolStatus(TypedDict):
    """Room 可以随原轮次回读的工具调用状态。"""

    call_id: str
    name: str
    state: str
    error: str | None
    target_ref: NotRequired[dict[str, str]]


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


def turn_context(db: sqlite3.Connection, turn: TurnRecord) -> tuple[Message, ...]:
    """读取本轮起点之前的已完成对话，派生分支沿父边继承历史。"""
    summary, rows, head = _history(db, turn, before_claim=False)
    prefix = (Message("user", "此前对话摘要：\n" + summary),) if summary is not None else ()
    room = turn.message.room
    scope = (room.project_id, room.room_id) if room else (None, None)
    history = [
        (sequence, (item,))
        for sequence, item in visible_fork_history(db, turn.delivery.branch_id, head, scope)
    ]
    history.extend(
        (
            row["sequence"],
            (turn_record(row).message.prompt(), Message("assistant", row["reply_text"])),
        )
        for row in rows
    )
    return prefix + tuple(
        message for _, items in sorted(history, key=lambda item: item[0])[-16:] for message in items
    )


def turn_has_attachments(db: sqlite3.Connection, turn: TurnRecord) -> bool:
    """领取时只检查本轮和可见历史的内容块，不组装模型输入。"""
    if any(block.type != "text" for block in turn.message.blocks):
        return True
    _, rows, _ = _history(db, turn, before_claim=True)
    return any(
        block.type != "text" for row in rows for block in content_blocks(json.loads(row["blocks"]))
    )


def adopted_summary(
    db: sqlite3.Connection, session_id: str, head: str | None, scope: tuple[str, str] | None
) -> sqlite3.Row | None:
    """只返回在指定链头祖先中实际采用的最近一个分支摘要。"""
    if (
        head is None
        or not db.execute(
            "SELECT 1 FROM branch_summary_versions WHERE session_id = ? LIMIT 1", (session_id,)
        ).fetchone()
    ):
        return None
    return db.execute(
        ANCESTORS
        + """SELECT v.* FROM ancestors a JOIN branch_summary_versions v USING (node_id)
                       JOIN action_chain_nodes n USING (node_id)
                       WHERE v.session_id = ? AND v.project_id IS ? AND v.room_id IS ?
                       ORDER BY n.sequence DESC LIMIT 1""",
        (head, session_id, *(scope or (None, None))),
    ).fetchone()


def summary_history(
    db: sqlite3.Connection,
    session_id: str,
    head: str,
    scope: tuple[str, str] | None,
    covered: int,
    keep_recent: int,
    batch: int,
) -> list[sqlite3.Row]:
    """保留近期完整对话，仅返回本作用域已完成历史中最早的有界增量。"""
    where = (
        f"WHERE {_VISIBLE_HISTORY} AND d.state = 'completed' AND r.message_id IS NOT NULL "
        "AND m.project_id IS ? AND m.room_id IS ? AND d.sequence > ?"
    )
    params = (head, session_id, *(scope or (None, None)), covered)
    cutoff = db.execute(
        ANCESTORS
        + "SELECT d.sequence "
        + _TURN_JOINS
        + where
        + " ORDER BY d.sequence DESC LIMIT 1 OFFSET ?",
        (*params, keep_recent - 1),
    ).fetchone()
    if cutoff is None:
        return []
    return db.execute(
        ANCESTORS + TURN_VIEW + where + " AND d.sequence < ? ORDER BY d.sequence LIMIT ?",
        (*params, cutoff[0], batch),
    ).fetchall()


def _history(
    db: sqlite3.Connection, turn: TurnRecord, *, before_claim: bool
) -> tuple[str | None, list[sqlite3.Row], str | None]:
    delivery, room = turn.delivery, turn.message.room
    scope = (room.project_id, room.room_id) if room else (None, None)
    branch = db.execute(
        "SELECT name, head_node_id FROM action_chain_branches WHERE branch_id = ?",
        (delivery.branch_id,),
    ).fetchone()
    lineage, arguments = "", (delivery.branch_id,)
    visible = "d.branch_id = ?"
    head = branch["head_node_id"]
    if not before_claim:
        (head,) = db.execute(
            "SELECT parent_node_id FROM action_chain_nodes "
            "WHERE turn_id = ? AND kind = 'turn_started'",
            (turn.turn_id,),
        ).fetchone()
    if branch["name"] != "main":
        lineage, arguments = ANCESTORS, (head, delivery.session_id)
        visible = _VISIBLE_HISTORY
    candidates = (
        _TURN_JOINS
        + f"""WHERE {visible} AND d.sequence < ? AND d.state = 'completed'
             AND r.message_id IS NOT NULL AND m.project_id IS ? AND m.room_id IS ?"""
    )
    params = (*arguments, delivery.sequence, *scope)
    checkpoint = adopted_summary(db, delivery.session_id, head, scope if room else None)
    if checkpoint is None:
        checkpoint_fields = "through_sequence" if before_claim else "through_sequence, summary"
        checkpoint = db.execute(
            f"""SELECT {checkpoint_fields} FROM context_checkpoints
               WHERE session_id = ? AND project_id IS ? AND room_id IS ?
               AND through_sequence < ?""",
            (delivery.session_id, *scope, delivery.sequence),
        ).fetchone()
        if (
            checkpoint
            and lineage
            and not db.execute(
                lineage + "SELECT 1 " + candidates + " AND d.sequence = ?",
                (*params, checkpoint["through_sequence"]),
            ).fetchone()
        ):
            checkpoint = None
    covered = checkpoint["through_sequence"] if checkpoint else 0
    fields = "m.blocks" if before_claim else _TURN_FIELDS
    rows = db.execute(
        lineage
        + "SELECT "
        + fields
        + candidates
        + " AND d.sequence > ? ORDER BY d.sequence DESC LIMIT 16",
        (*params, covered),
    ).fetchall()
    summary = checkpoint["summary"] if checkpoint and not before_claim else None
    return summary, rows, head if lineage else None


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
    after: int = 0,
    branch_id: str | None = None,
) -> tuple[TurnRecord, ...]:
    """从持久投递倒序读取 Room、会话或分支可见的轮次。"""
    validate_page(0 if before is None else before, limit)
    project_id, room_id = (room.project_id, room.room_id) if room else (None, None)
    query = (
        TURN_VIEW
        + """
        WHERE m.project_id IS ? AND m.room_id IS ? AND (? IS NULL OR d.sequence < ?)
          AND d.sequence > ?
    """
    )
    arguments = (project_id, room_id, before, before, after)
    if target is not None:
        query += " AND d.agent_id = ? AND d.session_id = ?"
        arguments += (target.agent_id, target.session_id)
    if branch_id is not None and target is not None:
        branch = db.execute(
            "SELECT name, head_node_id FROM action_chain_branches WHERE branch_id = ?",
            (branch_id,),
        ).fetchone()
        if branch["name"] == "main":
            query += " AND d.branch_id = ?"
            arguments += (branch_id,)
        else:
            query = ANCESTORS + query + f" AND (d.branch_id = ? OR {_VISIBLE_HISTORY})"
            arguments = (branch["head_node_id"], *arguments, branch_id, target.session_id)
    rows = db.execute(query + " ORDER BY d.sequence DESC LIMIT ?", (*arguments, limit))
    return tuple(turn_record(row) for row in rows)


def room_tool_statuses(
    db: sqlite3.Connection, room: RoomAddress, turn_ids: tuple[str, ...]
) -> dict[str, list[RoomToolStatus]]:
    """按当前页轮次批量读取调用状态，保留模型批次顺序。"""
    if not turn_ids:
        return {}
    rows = db.execute(
        """SELECT c.turn_id, c.call_id, c.tool_name, c.target_ref,
                  CASE WHEN effect.message_id IS NULL THEN c.error_code END AS error_code,
                  CASE
                    WHEN effect.message_id IS NOT NULL THEN 'completed'
                    WHEN c.error_code IN ('TOOL_INTERRUPTED', 'TOOL_EFFECT_UNKNOWN') THEN 'unknown'
                    WHEN c.error_code IS NOT NULL
                         AND json_extract(c.result, '$.effect') = 'unknown' THEN 'unknown'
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
        status: RoomToolStatus = {
            "call_id": row["call_id"],
            "name": row["tool_name"],
            "state": row["display_state"],
            "error": row["error_code"],
        }
        if row["target_ref"] is not None:
            package, version, member = json.loads(row["target_ref"])
            status["target_ref"] = {"package": package, "version": version, "member": member}
        calls.setdefault(row["turn_id"], []).append(status)
    return calls
