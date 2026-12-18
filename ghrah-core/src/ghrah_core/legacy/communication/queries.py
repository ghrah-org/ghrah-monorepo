"""读取同一份 Message 事实，组装信箱和轮次视图。"""

import json
import sqlite3
from collections.abc import Iterator
from heapq import merge
from operator import itemgetter
from typing import NotRequired, TypedDict

from ghrah_core.legacy.agents.service.branch_fork import visible_fork_history
from ghrah_core.legacy.chat.actor import Message
from ghrah_core.legacy.chat.content import content_blocks
from ghrah_core.legacy.communication.records import (
    BranchTarget,
    DeliveryRecord,
    DeliveryState,
    MessageKind,
    MessageRecord,
    RoomAddress,
    TurnRecord,
)
from ghrah_core.legacy.errors import CoreError
from ghrah_core.legacy.persistence.action_chain_nodes import ActionNode, ActionNodes, turn_parent
from ghrah_core.legacy.persistence.database import read_snapshot

_TURN_FIELDS = """
d.*, t.turn_id, m.sender_id, m.sender_is_agent,
       m.sender_branch_id, m.sender_turn_id,
       m.client_request_id, m.text, m.kind, link.project_id, link.room_id, m.blocks,
       p.mode AS pause_mode,
       r.message_id AS reply_id, r.text AS reply_text, r.sender_turn_id AS reply_turn_id
"""
_TURN_JOINS = """
FROM deliveries d
JOIN turns t ON t.delivery_id = d.delivery_id
JOIN messages m ON m.message_id = d.message_id
LEFT JOIN room_message_links link ON link.message_id = d.message_id
LEFT JOIN messages r ON r.message_id = d.reply_message_id
LEFT JOIN turn_pauses p ON p.delivery_id = d.delivery_id AND p.generation = d.execution_generation
"""
TURN_VIEW = "SELECT " + _TURN_FIELDS + _TURN_JOINS
_HISTORY_FROM = """
    FROM deliveries d JOIN messages m ON m.message_id = d.message_id
    LEFT JOIN room_message_links link ON link.message_id = d.message_id
    JOIN messages r ON r.message_id = d.reply_message_id
    WHERE d.branch_id = ? AND d.sequence > ? AND d.sequence <= ? AND d.state = 'completed'
"""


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
    with read_snapshot(db):
        return _turn_context(db, turn)


def _turn_context(db: sqlite3.Connection, turn: TurnRecord) -> tuple[Message, ...]:
    checkpoint, bounds, head = _history_scope(db, turn, before_claim=False)
    covered = checkpoint["through_sequence"] if checkpoint else 0
    history = (
        (sequence, (item,))
        for sequence, item in visible_fork_history(
            db, turn.delivery.agent_id, turn.delivery.branch_id, head
        )
    )
    streams = [
        _branch_dialogue(db, branch_id, covered, upper) for branch_id, upper in bounds.items()
    ]
    messages = [Message("user", "此前对话摘要：\n" + checkpoint["summary"])] if checkpoint else []
    for _, items in merge(history, *streams, key=itemgetter(0)):
        messages.extend(items)
    return tuple(messages)


def _branch_dialogue(
    db: sqlite3.Connection, branch_id: str, covered: int, upper: int
) -> Iterator[tuple[int, tuple[Message, Message]]]:
    query = (
        "SELECT d.sequence, m.text, m.blocks, link.project_id, link.room_id, r.text AS reply "
        + _HISTORY_FROM
        + " ORDER BY d.sequence"
    )
    for row in db.execute(query, (branch_id, covered, upper)):
        room = (row["project_id"], row["room_id"]) if row["room_id"] is not None else None
        prompt = Message("user", row["text"], content_blocks(json.loads(row["blocks"])), room)
        yield row["sequence"], (prompt, Message("assistant", row["reply"]))


def turn_has_attachments(db: sqlite3.Connection, turn: TurnRecord) -> bool:
    """按模型历史的可见范围检查附件，首个命中即可决定领取方式。"""
    if any(block.type != "text" for block in turn.message.blocks):
        return True
    with read_snapshot(db):
        checkpoint, bounds, _ = _history_scope(db, turn, before_claim=True)
        covered = checkpoint["through_sequence"] if checkpoint else 0
        query = (
            "SELECT 1 " + _HISTORY_FROM + " AND EXISTS (SELECT 1 FROM json_each(m.blocks) "
            "WHERE json_extract(value, '$.type') != 'text') LIMIT 1"
        )
        return any(
            db.execute(query, (branch_id, covered, upper)).fetchone() is not None
            for branch_id, upper in bounds.items()
        )


def adopted_summary(db: sqlite3.Connection, agent_id: str, head: str | None) -> sqlite3.Row | None:
    """只返回在指定链头祖先中实际采用的最近一个分支摘要。"""
    with read_snapshot(db):
        return _adopted_summary(db, ActionNodes(db), agent_id, head)


def _adopted_summary(
    db: sqlite3.Connection,
    nodes: ActionNodes,
    agent_id: str,
    head: str | None,
    prefixes: dict[str, ActionNode] | None = None,
) -> sqlite3.Row | None:
    if head is None:
        return None
    summaries = db.execute(
        """SELECT * FROM branch_summary_versions
           WHERE agent_id = ?""",
        (agent_id,),
    ).fetchall()
    if not summaries:
        return None
    if prefixes is None:
        prefixes = nodes.prefix_heads(agent_id, head)
    latest, sequence = None, 0
    for summary in summaries:
        node = nodes.node(agent_id, summary["node_id"])
        if node is None or node.kind != "summary_adopted":
            continue
        prefix = prefixes.get(node.branch_id)
        if prefix is not None and sequence < node.sequence <= prefix.sequence:
            latest, sequence = summary, node.sequence
    return latest


def summary_history(
    db: sqlite3.Connection,
    agent_id: str,
    head: str,
    covered: int,
    keep_recent: int,
    batch: int,
) -> list[sqlite3.Row]:
    """保留近期完整对话，仅返回本作用域已完成历史中最早的有界增量。"""
    where = (
        """WHERE d.agent_id = ?
        AND t.turn_id IN (SELECT turn_id FROM ancestors WHERE kind = 'turn_completed') """
        "AND d.state = 'completed' AND r.message_id IS NOT NULL "
        "AND d.sequence > ?"
    )
    lineage, ancestors = ActionNodes(db).lineage(agent_id, head, kinds=("turn_completed",))
    params = (*ancestors, agent_id, covered)
    cutoff = db.execute(
        lineage
        + "SELECT d.sequence "
        + _TURN_JOINS
        + where
        + " ORDER BY d.sequence DESC LIMIT 1 OFFSET ?",
        (*params, keep_recent - 1),
    ).fetchone()
    if cutoff is None:
        return []
    return db.execute(
        lineage + TURN_VIEW + where + " AND d.sequence < ? ORDER BY d.sequence LIMIT ?",
        (*params, cutoff[0], batch),
    ).fetchall()


def _history_scope(
    db: sqlite3.Connection, turn: TurnRecord, *, before_claim: bool
) -> tuple[sqlite3.Row | None, dict[str, int], str | None]:
    delivery = turn.delivery
    branch = db.execute(
        "SELECT name, head_node_id FROM action_chain_branches WHERE branch_id = ?",
        (delivery.branch_id,),
    ).fetchone()
    head = branch["head_node_id"]
    if not before_claim:
        head = turn_parent(db, turn.turn_id)
        if head is None:
            raise CoreError("STALE_DELIVERY", "领取尚未关联轮次起点")

    nodes = ActionNodes(db)
    upper = delivery.sequence - 1
    prefixes = None
    if branch["name"] == "main":
        bounds = {delivery.branch_id: upper}
    else:
        prefixes = nodes.prefix_heads(delivery.agent_id, head)
        bounds = nodes.prefix_delivery_bounds(prefixes, upper)
    checkpoint = _adopted_summary(db, nodes, delivery.agent_id, head, prefixes)
    return checkpoint, bounds, head if prefixes is not None else None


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
    target: BranchTarget | None = None,
    after: int = 0,
) -> tuple[TurnRecord, ...]:
    """从持久投递倒序读取 Room 或分支可见的轮次。"""
    validate_page(0 if before is None else before, limit)
    query = TURN_VIEW + " WHERE (? IS NULL OR d.sequence < ?) AND d.sequence > ?"
    arguments = (before, before, after)
    if room is not None:
        query += " AND link.project_id = ? AND link.room_id = ?"
        arguments += (room.project_id, room.room_id)
    if target is not None:
        query += " AND d.agent_id = ?"
        arguments += (target.agent_id,)
    with read_snapshot(db):
        if target is not None:
            branch_id = target.branch_id
            branch = db.execute(
                "SELECT name, head_node_id FROM action_chain_branches WHERE branch_id = ?",
                (branch_id,),
            ).fetchone()
            if branch["name"] == "main":
                query += " AND d.branch_id = ?"
                arguments += (branch_id,)
            else:
                nodes = ActionNodes(db)
                prefixes = nodes.prefix_heads(target.agent_id, branch["head_node_id"])
                bounds = nodes.prefix_delivery_bounds(prefixes, (before or 2**63) - 1)
                query += """ AND (
                    d.branch_id = ?
                    OR (d.state = 'completed' AND EXISTS (
                        SELECT 1 FROM json_each(?) b
                        WHERE b.key = d.branch_id AND d.sequence <= b.value
                    ))
                )"""
                arguments += (branch_id, json.dumps(bounds))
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
           JOIN room_message_links link ON link.message_id = d.message_id
           LEFT JOIN managed_message_effects effect ON effect.turn_id = c.turn_id
                AND effect.model_step = c.model_step AND effect.position = c.position
           WHERE link.project_id = ? AND link.room_id = ?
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
