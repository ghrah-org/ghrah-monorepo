"""读取同一份 Message 事实，组装信箱和轮次视图。"""

import json
import sqlite3
from typing import NotRequired, TypedDict

from ghrah.agents.agent_state import context_at, context_references
from ghrah.agents.branch_fork import dialogue
from ghrah.chat.actor import Message
from ghrah.chat.content import content_blocks
from ghrah.communication.records import (
    BranchTarget,
    DeliveryRecord,
    DeliveryState,
    DeliveryView,
    MessageKind,
    MessageRecord,
    RoomAddress,
    TurnRecord,
)
from ghrah.errors import CoreError
from ghrah.persistence.action_chain_nodes import ActionNodes, turn_parent
from ghrah.persistence.agent_events import branch_cutoff
from ghrah.persistence.database import read_snapshot
from ghrah.validation import identifier

_TURN_FIELDS = """
d.*, t.turn_id, c.iteration, c.position, m.sender_id, m.sender_is_agent,
       m.sender_branch_id, m.sender_turn_id,
       m.client_request_id, m.text, m.kind, link.project_id, link.room_id, m.blocks,
       p.mode AS pause_mode, bg.result_ref,
       r.message_id AS reply_id, r.text AS reply_text, r.sender_turn_id AS reply_turn_id
"""
_TURN_JOINS = """
FROM deliveries d
LEFT JOIN background_results bg ON bg.delivery_id=d.delivery_id
LEFT JOIN delivery_consumptions c ON c.delivery_id = d.delivery_id
LEFT JOIN turns t ON t.turn_id=c.turn_id
JOIN messages m ON m.message_id = d.message_id
LEFT JOIN room_message_links link ON link.message_id = d.message_id
LEFT JOIN messages r ON r.message_id = d.reply_message_id
LEFT JOIN turn_pauses p ON p.delivery_id = d.delivery_id AND p.generation = d.execution_generation
"""
TURN_VIEW = "SELECT " + _TURN_FIELDS + _TURN_JOINS


class RoomToolStatus(TypedDict):
    """Room 可以随原轮次回读的工具调用状态。"""

    call_id: str
    name: str
    state: str
    error: str | None
    target_ref: NotRequired[dict[str, str]]


def delivery_view(row: sqlite3.Row) -> DeliveryView:
    """从一次一致性读取构造不可变投递视图。"""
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
        row["purpose"],
        row["target_turn_id"],
        row["iteration"],
        row["position"],
        row["result_ref"],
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
    view = TurnRecord if delivery.position == 0 else DeliveryView
    return view(row["turn_id"], message, delivery, reply)


def read_external_message(
    db: sqlite3.Connection,
    sender_id: str,
    *,
    message_id: str | None,
    delivery_id: str | None,
    turn_id: str | None,
) -> tuple[DeliveryView, ...]:
    """按轮次只返回触发投递，补充消息仍用各自的消息或投递标识读取。"""
    identifier(sender_id, "外部发送者标识")
    if turn_id is not None:
        if message_id is not None or delivery_id is not None:
            raise CoreError("INVALID_ARGUMENT", "轮次标识不能与消息或投递标识混用")
        identifier(turn_id, "轮次标识")
        where, key = "t.turn_id = ? AND c.position = 0 AND link.room_id IS NULL", turn_id
    elif message_id is not None:
        identifier(message_id, "消息标识")
        where, key = "m.message_id = ?", message_id
    else:
        identifier(delivery_id, "投递标识")
        where, key = "d.delivery_id = ?", delivery_id
    rows = db.execute(
        TURN_VIEW + f" WHERE m.sender_is_agent=0 AND m.sender_id=? AND {where} ORDER BY d.sequence",
        (sender_id, key),
    ).fetchall()
    if not rows:
        raise CoreError("MESSAGE_NOT_FOUND", "没有该调用者发出的消息")
    return tuple(delivery_view(row) for row in rows)


def read_delivery(db: sqlite3.Connection, agent_id: str, delivery_id: str) -> DeliveryView:
    """按稳定的投递身份查询，未领取时没有轮次。"""
    row = db.execute(
        TURN_VIEW + " WHERE d.agent_id=? AND d.delivery_id=?", (agent_id, delivery_id)
    ).fetchone()
    if row is None:
        raise CoreError("DELIVERY_NOT_FOUND", "Agent 的投递不存在")
    return delivery_view(row)


def read_turn(db: sqlite3.Connection, agent_id: str, turn_id: str) -> TurnRecord:
    """按接收 Agent 读取指定轮次及控制状态。"""
    row = db.execute(
        TURN_VIEW + " WHERE d.agent_id = ? AND t.turn_id = ? AND c.position=0", (agent_id, turn_id)
    ).fetchone()
    if row is None:
        raise CoreError("TURN_NOT_FOUND", "Agent 的消息轮次不存在")
    return turn_record(row)


def turn_record(row: sqlite3.Row) -> TurnRecord:
    """仅触发投递可以作为轮次控制对象。"""
    turn = delivery_view(row)
    if not isinstance(turn, TurnRecord):
        raise CoreError("TURN_NOT_FOUND", "投递尚无可控制的轮次")
    return turn


def turn_context(db: sqlite3.Connection, turn: TurnRecord) -> tuple[tuple[Message, ...], int]:
    """只读领取时的基点，之后的回复、结算和摘要均不可见。"""
    with read_snapshot(db):
        parent = turn_parent(db, turn.turn_id)
        if parent is None:
            raise CoreError("STALE_DELIVERY", "领取尚未关联轮次起点")
        context = context_at(db, turn.delivery.agent_id, parent)
        return dialogue(context), int(context.summary is not None)


def turn_has_attachments(db: sqlite3.Connection, turn: DeliveryView) -> bool:
    """按与模型输入相同的可见前缀检查附件，包括尚未结算的派生片段。"""
    if any(block.type != "text" for block in turn.message.blocks):
        return True
    with read_snapshot(db):
        (head,) = db.execute(
            "SELECT head_node_id FROM action_chain_branches WHERE branch_id=?",
            (turn.delivery.branch_id,),
        ).fetchone()
        if not head:
            return False
        _, ids = context_references(db, turn.delivery.agent_id, head)
        return (
            db.execute(
                """SELECT 1 FROM json_each(?) ids
                JOIN agent_events e ON e.node_id=ids.value
                JOIN deliveries d ON d.delivery_id=e.delivery_id
                JOIN messages m ON m.message_id=d.message_id
                WHERE e.kind='message_adopted' AND EXISTS (
                    SELECT 1 FROM json_each(m.blocks) WHERE value ->> 'type'!='text'
                ) LIMIT 1""",
                (json.dumps(ids),),
            ).fetchone()
            is not None
        )


def adopted_summary(db: sqlite3.Connection, agent_id: str, head: str | None) -> sqlite3.Row | None:
    """只读指定节点的最近完整检查点。"""
    if head is None:
        return None
    with read_snapshot(db):
        return context_references(db, agent_id, head)[0]


def summary_inputs(
    db: sqlite3.Connection, row: sqlite3.Row
) -> tuple[TurnRecord, tuple[Message, ...]]:
    """按轮内采用顺序返回触发消息与补充，供正式摘要逐条比对。"""
    turn = turn_record(row)
    extras = db.execute(
        TURN_VIEW + " WHERE c.turn_id=? AND c.position>0 ORDER BY c.position",
        (turn.turn_id,),
    )
    return turn, (
        turn.message.prompt(),
        *(delivery_view(extra).message.prompt() for extra in extras),
    )


def summary_history(
    db: sqlite3.Connection,
    agent_id: str,
    head: str,
    branch_id: str,
    covered: int,
    keep_recent: int,
    batch: int,
) -> list[sqlite3.Row]:
    """保留近期完整对话，仅返回本作用域已完成历史中最早的有界增量。"""
    # 连续前缀在首个未结算组停止，不可跨过派生片段再用序号覆盖它。
    with read_snapshot(db):
        _, ids = context_references(db, agent_id, head)
        cutoffs = {branch_id: 2**63 - 1}
        rows = db.execute(
            """WITH visible AS (
                SELECT e.turn_id, e.branch_id, e.node_id, max(ids.key) AS ordinal
                FROM json_each(?) ids JOIN agent_events e ON e.node_id=ids.value
                GROUP BY e.turn_id
            ) SELECT v.node_id, v.branch_id AS source, finish.position AS finished, """
            + _TURN_FIELDS
            + _TURN_JOINS
            + """
            JOIN visible v ON v.turn_id=t.turn_id
            LEFT JOIN turn_ends finish ON finish.turn_id=t.turn_id AND finish.base_node_id=v.node_id
            WHERE c.position=0 AND d.agent_id=? AND d.sequence>? ORDER BY v.ordinal""",
            (json.dumps(ids), agent_id, covered),
        ).fetchall()
        complete = []
        for row in rows:
            if row["source"] not in cutoffs:
                cutoffs[row["source"]] = branch_cutoff(db, branch_id, row["source"])
            if (
                row["reply_id"] is None
                or row["finished"] is None
                or row["finished"] > cutoffs[row["source"]]
            ):
                break
            complete.append(row)
        return complete[:-keep_recent][:batch]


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
) -> tuple[DeliveryView, ...]:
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
                bounds = nodes.prefix_delivery_bounds(prefixes, (before or 2**63) - 1, branch_id)
                query += """ AND (
                    d.branch_id = ?
                    OR (d.state = 'completed' AND EXISTS (
                        SELECT 1 FROM json_each(?) b
                        WHERE b.key = d.branch_id AND (
                            SELECT sequence FROM deliveries WHERE delivery_id=t.delivery_id
                        ) <= b.value
                    ))
                )"""
                arguments += (branch_id, json.dumps(bounds))
        rows = db.execute(query + " ORDER BY d.sequence DESC LIMIT ?", (*arguments, limit))
        return tuple(delivery_view(row) for row in rows)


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
                    WHEN c.effect_state='unknown' THEN 'unknown'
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
