"""将可验证的冷热轮次前缀还原成只读的模型历史。"""

import json
import sqlite3
from collections.abc import Iterator

from ghrah.chat.actor import Message
from ghrah.errors import CoreError
from ghrah.persistence.action_chain_nodes import ActionNodes
from ghrah.persistence.action_chain_record import ActionNode
from ghrah.persistence.database import read_snapshot

TERMINAL_NODES = frozenset(("turn_completed", "turn_failed", "turn_interrupted"))
_PARTIAL = frozenset(("turn_started", "model_replied", "tool_returned"))
FORK_HISTORY_BYTES = 65536


def fork_history(
    db: sqlite3.Connection, node: ActionNode, branch_id: str
) -> tuple[str | None, str | None]:
    """返回可继承的历史文本或无法从该节点派生的原因。"""
    if node.kind in TERMINAL_NODES or node.kind in ("root", "summary_adopted"):
        return None, None
    with read_snapshot(db):
        nodes = ActionNodes(db)
        if node.kind == "configuration_changed":
            prior = next(
                (
                    item
                    for item in nodes.ancestors(node.session_id, node.parent_node_id)
                    if item.turn_id
                ),
                None,
            )
            if (
                prior is None
                or prior.kind in TERMINAL_NODES
                or _saved(db, branch_id, prior.node_id)
            ):
                return None, None
            return None, "该节点之前的轮次仍缺少确定的继承状态"
        if node.kind not in _PARTIAL:
            return None, "该节点仍在请求、等待或续跑阶段"
        saved = _saved(db, branch_id, node.node_id)
        return (saved, None) if saved is not None else _reconstruct(db, node, nodes)


def _saved(db: sqlite3.Connection, branch_id: str, node_id: str) -> str | None:
    row = db.execute(
        "SELECT history FROM action_fork_history WHERE branch_id = ? AND node_id = ?",
        (branch_id, node_id),
    ).fetchone()
    return row[0] if row is not None else None


def _reconstruct(
    db: sqlite3.Connection, node: ActionNode, nodes: ActionNodes
) -> tuple[str | None, str | None]:
    prefix = []
    for item in nodes.ancestors(node.session_id, node.node_id):
        if item.turn_id == node.turn_id:
            prefix.append(item)
            if item.kind == "turn_started":
                break
        elif item.turn_id is not None:
            break
    if not prefix or prefix[-1].kind != "turn_started":
        return None, "该轮缺少可验证的起点"
    message = db.execute(
        "SELECT m.text, m.blocks FROM turns JOIN deliveries USING (delivery_id) "
        "JOIN messages m USING (message_id) WHERE turn_id = ?",
        (node.turn_id,),
    ).fetchone()
    if message is None:
        return None, "该轮缺少可验证的输入"
    if any(block["type"] != "text" for block in json.loads(message["blocks"])):
        return None, "该轮包含附件，暂时无法重建轮次内历史"
    evidence = [{"用户输入": message["text"]}]
    pending = set()
    for item in reversed(prefix):
        match item.kind:
            case "model_replied":
                row = db.execute(
                    "SELECT text FROM action_model_replies WHERE node_id = ?", (item.node_id,)
                ).fetchone()
                if row is None:
                    return None, "可见模型回执未持久化，无法重建该节点"
                if row[0]:
                    evidence.append({"模型已返回": row[0]})
            case "tool_requested":
                pending.add(item.call_id)
            case "tool_returned":
                row = db.execute(
                    "SELECT result FROM managed_tool_calls WHERE turn_id = ? AND call_id = ? "
                    "AND state = 'returned' AND execution_generation = ?",
                    (item.turn_id, item.call_id, item.execution_generation),
                ).fetchone()
                result = json.loads(row[0]) if row is not None else None
                if row is None or (
                    item.error_code
                    and isinstance(result, dict)
                    and result.get("effect") == "unknown"
                ):
                    return None, "工具缺少已确认的结果，无法重建该节点"
                pending.discard(item.call_id)
                evidence.append({"工具": item.tool_name, "结果": result})
    if pending:
        return None, "该节点仍有未结算的工具调用"
    history = json.dumps(evidence, ensure_ascii=False)
    if len(history.encode()) > FORK_HISTORY_BYTES:
        return None, "该轮历史超过可重建范围"
    return history, None


def _visible_fragments(
    db: sqlite3.Connection, session_id: str, branch_id: str, head: str | None
) -> Iterator[tuple[ActionNode, str]]:
    rows = db.execute(
        "SELECT node_id, history FROM action_fork_history WHERE branch_id = ?", (branch_id,)
    ).fetchall()
    if not rows or head is None:
        return
    nodes = ActionNodes(db)
    prefixes = nodes.prefix_heads(session_id, head)
    for row in rows:
        node = nodes.node(session_id, row["node_id"])
        if node is None or node.turn_id is None:
            raise CoreError("ACTION_CHAIN_CORRUPT", "分支历史片段引用无效")
        prefix = prefixes.get(node.branch_id)
        if prefix is not None and node.sequence <= prefix.sequence:
            yield node, row["history"]


def visible_fork_history(
    db: sqlite3.Connection,
    session_id: str,
    branch_id: str,
    head: str | None,
    scope: tuple[str | None, str | None],
) -> tuple[tuple[int, Message], ...]:
    """从当前分支携带的片段中取每轮可见的最新记录，按投递作用域筛选。"""
    results = {}
    with read_snapshot(db):
        for node, history in _visible_fragments(db, session_id, branch_id, head):
            row = db.execute(
                "SELECT d.sequence FROM turns JOIN deliveries d USING (delivery_id) "
                "JOIN messages m USING (message_id) "
                "WHERE turn_id = ? AND m.project_id IS ? AND m.room_id IS ?",
                (node.turn_id, *scope),
            ).fetchone()
            if row is None:
                continue
            key = row["sequence"]
            if key not in results or node.sequence > results[key][0]:
                results[key] = (node.sequence, history)
    return tuple(
        (
            sequence,
            Message("assistant", "派生前已记录的对话片段（历史资料）\n" + results[sequence][1]),
        )
        for sequence in sorted(results)[-16:]
    )


def inherit_fork_history(
    db: sqlite3.Connection,
    branch_id: str,
    source_branch_id: str,
    anchor: ActionNode,
    history: str | None,
) -> None:
    """保留来源分支在派生点可见的片段，并增加派生点自己的片段。"""
    db.executemany(
        "INSERT INTO action_fork_history VALUES (?, ?, ?)",
        (
            (branch_id, node.node_id, fragment)
            for node, fragment in _visible_fragments(
                db, anchor.session_id, source_branch_id, anchor.node_id
            )
        ),
    )
    if history is not None:
        db.execute(
            "INSERT OR IGNORE INTO action_fork_history VALUES (?, ?, ?)",
            (branch_id, anchor.node_id, history),
        )
