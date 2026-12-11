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
from ghrah.persistence.action_chain_nodes import ActionNode, ActionNodes, turn_parent
from ghrah.persistence.database import read_snapshot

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
_CONTEXT_HISTORY_LIMIT = 16
_HAS_ORIGIN = "EXISTS (SELECT 1 FROM action_chain_turn_origins o WHERE o.turn_id = t.turn_id)"
_NO_ORIGIN = f"NOT {_HAS_ORIGIN}"
_MAIN_BRANCH = "SELECT branch_id FROM action_chain_branches WHERE session_id = ? AND name = 'main'"


# 旧库中早于 ActionChain 的轮次仅补入沿用旧历史的分支。
def _legacy_branch(db: sqlite3.Connection, session_id: str, branch_id: str) -> str | None:
    row = db.execute(
        _MAIN_BRANCH + " AND NOT EXISTS ("
        "SELECT 1 FROM action_chain_branch_bases WHERE branch_id = ?)",
        (session_id, branch_id),
    ).fetchone()
    return row[0] if row is not None else None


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
    with read_snapshot(db):
        return _turn_context(db, turn)


def _turn_context(db: sqlite3.Connection, turn: TurnRecord) -> tuple[Message, ...]:
    summary, rows, head = _history(db, turn, before_claim=False)
    prefix = (Message("user", "此前对话摘要：\n" + summary),) if summary is not None else ()
    room = turn.message.room
    scope = (room.project_id, room.room_id) if room else (None, None)
    history = [
        (sequence, (item,))
        for sequence, item in visible_fork_history(
            db, turn.delivery.session_id, turn.delivery.branch_id, head, scope
        )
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
    with read_snapshot(db):
        return _adopted_summary(db, ActionNodes(db), session_id, head, scope or (None, None))


def _adopted_summary(
    db: sqlite3.Connection,
    nodes: ActionNodes,
    session_id: str,
    head: str | None,
    scope: tuple[str | None, str | None],
    prefixes: dict[str, ActionNode] | None = None,
) -> sqlite3.Row | None:
    if head is None:
        return None
    summaries = db.execute(
        """SELECT * FROM branch_summary_versions
           WHERE session_id = ? AND project_id IS ? AND room_id IS ?""",
        (session_id, *scope),
    ).fetchall()
    if not summaries:
        return None
    if prefixes is None:
        prefixes = nodes.prefix_heads(session_id, head)
    latest, sequence = None, 0
    for summary in summaries:
        # 兼容 Session 的摘要可能挂在已经封存的轮次终点。
        node = nodes.node(session_id, summary["node_id"])
        if node is None or node.kind not in ("summary_adopted", "turn_completed"):
            continue
        prefix = prefixes.get(node.branch_id)
        if prefix is not None and sequence < node.sequence <= prefix.sequence:
            latest, sequence = summary, node.sequence
    return latest


def summary_history(
    db: sqlite3.Connection,
    session_id: str,
    branch_id: str,
    head: str,
    scope: tuple[str, str] | None,
    covered: int,
    keep_recent: int,
    batch: int,
) -> list[sqlite3.Row]:
    """保留近期完整对话，仅返回本作用域已完成历史中最早的有界增量。"""
    where = (
        "WHERE d.session_id = ? AND ("
        "t.turn_id IN (SELECT turn_id FROM ancestors WHERE kind = 'turn_completed') "
        f"OR (d.branch_id = ? AND {_NO_ORIGIN})) "
        "AND d.state = 'completed' AND r.message_id IS NOT NULL "
        "AND m.project_id IS ? AND m.room_id IS ? AND d.sequence > ?"
    )
    lineage, ancestors = ActionNodes(db).lineage(session_id, head, kinds=("turn_completed",))
    legacy = _legacy_branch(db, session_id, branch_id)
    params = (*ancestors, session_id, legacy, *(scope or (None, None)), covered)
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


def _history(
    db: sqlite3.Connection, turn: TurnRecord, *, before_claim: bool
) -> tuple[str | None, list[sqlite3.Row], str | None]:
    delivery, room = turn.delivery, turn.message.room
    scope = (room.project_id, room.room_id) if room else (None, None)
    with read_snapshot(db):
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
        legacy = None
        if branch["name"] == "main":
            bounds = {delivery.branch_id: upper}
        else:
            prefixes = nodes.prefix_heads(delivery.session_id, head)
            bounds = nodes.prefix_delivery_bounds(prefixes, upper)
            legacy = _legacy_branch(db, delivery.session_id, delivery.branch_id)
        checkpoint = _adopted_summary(db, nodes, delivery.session_id, head, scope, prefixes)
        if checkpoint is None and (prefixes is None or legacy is not None):
            checkpoint = db.execute(
                """SELECT through_sequence, summary FROM context_checkpoints
                   WHERE session_id = ? AND project_id IS ? AND room_id IS ?
                     AND through_sequence <= ?""",
                (delivery.session_id, *scope, upper),
            ).fetchone()
            if (
                checkpoint is not None
                and legacy is not None
                and not _checkpoint_visible(
                    db, checkpoint["through_sequence"], scope, bounds, legacy
                )
            ):
                checkpoint = None

        covered = checkpoint["through_sequence"] if checkpoint else 0
        fields = "m.blocks, d.sequence" if before_claim else _TURN_FIELDS
        rows = _latest_context_rows(db, fields, scope, bounds, covered, legacy, upper)
        summary = checkpoint["summary"] if checkpoint and not before_claim else None
    return summary, rows, head if prefixes is not None else None


def _checkpoint_visible(
    db: sqlite3.Connection,
    sequence: int,
    scope: tuple[str | None, str | None],
    bounds: dict[str, int],
    legacy: str,
) -> bool:
    row = db.execute(
        f"""SELECT d.branch_id, {_NO_ORIGIN} AS legacy
            {_TURN_JOINS}
            WHERE d.sequence = ? AND d.state = 'completed' AND r.message_id IS NOT NULL
              AND m.project_id IS ? AND m.room_id IS ?""",
        (sequence, *scope),
    ).fetchone()
    if row is None:
        return False
    branch_id = row["branch_id"]
    return branch_id == legacy if row["legacy"] else sequence <= bounds.get(branch_id, 0)


def _latest_context_rows(
    db: sqlite3.Connection,
    fields: str,
    scope: tuple[str | None, str | None],
    bounds: dict[str, int],
    covered: int,
    legacy: str | None,
    upper: int,
) -> list[sqlite3.Row]:
    query = (
        "SELECT "
        + fields
        + _TURN_JOINS
        + """WHERE d.branch_id = ? AND d.sequence <= ? AND d.sequence > ?
               AND d.state = 'completed' AND r.message_id IS NOT NULL
               AND m.project_id IS ? AND m.room_id IS ?"""
    )
    limit = f" ORDER BY d.sequence DESC LIMIT {_CONTEXT_HISTORY_LIMIT}"
    modern = f" AND {_HAS_ORIGIN}" if legacy is not None else ""
    rows = [
        row
        for branch_id, bound in bounds.items()
        for row in db.execute(query + modern + limit, (branch_id, bound, covered, *scope))
    ]
    rows.sort(key=lambda row: row["sequence"], reverse=True)
    rows = rows[:_CONTEXT_HISTORY_LIMIT]
    if legacy is not None:
        lower = rows[-1]["sequence"] if len(rows) == _CONTEXT_HISTORY_LIMIT else covered
        rows.extend(
            db.execute(query + f" AND {_NO_ORIGIN}" + limit, (legacy, upper, lower, *scope))
        )
        rows.sort(key=lambda row: row["sequence"], reverse=True)
    return rows[:_CONTEXT_HISTORY_LIMIT]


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
    with read_snapshot(db):
        if branch_id is not None and target is not None:
            branch = db.execute(
                "SELECT name, head_node_id FROM action_chain_branches WHERE branch_id = ?",
                (branch_id,),
            ).fetchone()
            if branch["name"] == "main":
                query += " AND d.branch_id = ?"
                arguments += (branch_id,)
            else:
                nodes = ActionNodes(db)
                prefixes = nodes.prefix_heads(target.session_id, branch["head_node_id"])
                bounds = nodes.prefix_delivery_bounds(prefixes, (before or 2**63) - 1)
                query += f""" AND (
                    d.branch_id = ?
                    OR (d.branch_id = ? AND {_NO_ORIGIN})
                    OR (d.state = 'completed' AND EXISTS (
                        SELECT 1 FROM json_each(?) b
                        WHERE b.key = d.branch_id AND d.sequence <= b.value
                    ))
                )"""
                legacy = _legacy_branch(db, target.session_id, branch_id)
                arguments += (branch_id, legacy, json.dumps(bounds))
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
