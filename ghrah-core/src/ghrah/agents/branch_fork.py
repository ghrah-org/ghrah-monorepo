"""将可验证的轮次前缀还原成只读的模型历史。"""

import json
import sqlite3
from typing import Protocol

from ghrah.chat.actor import Message
from ghrah.persistence.action_chain_schema import ANCESTORS

TERMINAL_NODES = frozenset(("turn_completed", "turn_failed", "turn_interrupted"))
_PARTIAL = frozenset(("turn_started", "model_replied", "tool_returned"))
FORK_HISTORY_BYTES = 65536


class ForkNode(Protocol):
    """派生判断所需的节点标识和种类。"""

    @property
    def node_id(self) -> str:
        """节点标识。"""
        ...

    @property
    def kind(self) -> str:
        """节点种类。"""
        ...


def fork_history(
    db: sqlite3.Connection, node: ForkNode, branch_id: str
) -> tuple[str | None, str | None]:
    """返回可继承的历史文本或无法从该节点派生的原因。"""
    if node.kind in TERMINAL_NODES or node.kind in ("root", "summary_adopted"):
        return None, None
    if node.kind == "configuration_changed":
        prior = db.execute(
            ANCESTORS
            + """SELECT n.kind, f.node_id AS checked FROM ancestors a
                 JOIN action_chain_nodes n USING (node_id)
                 LEFT JOIN action_fork_history f ON f.node_id = n.node_id AND f.branch_id = ?
                 WHERE n.turn_id IS NOT NULL ORDER BY n.sequence DESC LIMIT 1""",
            (node.node_id, branch_id),
        ).fetchone()
        if prior is None or prior["kind"] in TERMINAL_NODES or prior["checked"] is not None:
            return None, None
        return None, "该节点之前的轮次仍缺少确定的继承状态"
    if node.kind not in _PARTIAL:
        return None, "该节点仍在请求、等待或续跑阶段"

    cached = db.execute(
        "SELECT history FROM action_fork_history WHERE branch_id = ? AND node_id = ?",
        (branch_id, node.node_id),
    ).fetchone()
    if cached is not None:
        return cached[0], None

    rows = db.execute(
        ANCESTORS
        + """SELECT n.kind, n.call_id, n.tool_name, n.error_code, r.text AS model_text,
                    c.result, m.text, m.blocks
             FROM ancestors a JOIN action_chain_nodes n USING (node_id)
             JOIN turns t ON t.turn_id = n.turn_id
             JOIN deliveries d USING (delivery_id) JOIN messages m USING (message_id)
             LEFT JOIN action_model_replies r USING (node_id)
             LEFT JOIN managed_tool_calls c ON c.turn_id = n.turn_id
                   AND c.call_id = n.call_id AND c.state = 'returned'
                   AND c.execution_generation = n.execution_generation
             WHERE n.turn_id = (SELECT turn_id FROM action_chain_nodes WHERE node_id = ?)
             ORDER BY n.sequence""",
        (node.node_id, node.node_id),
    ).fetchall()
    if not rows or rows[0]["kind"] != "turn_started":
        return None, "该轮缺少可验证的起点"
    first = rows[0]
    if any(block["type"] != "text" for block in json.loads(first["blocks"])):
        return None, "该轮包含附件，暂时无法重建轮次内历史"
    evidence = [{"用户输入": first["text"]}]
    pending: set[str] = set()
    for row in rows:
        match row["kind"]:
            case "model_replied":
                if row["model_text"] is None:
                    return None, "可见模型回执未持久化，无法重建该节点"
                if row["model_text"]:
                    evidence.append({"模型已返回": row["model_text"]})
            case "tool_requested":
                pending.add(row["call_id"])
            case "tool_returned":
                result = json.loads(row["result"]) if row["result"] is not None else None
                if row["result"] is None or (
                    row["error_code"]
                    and isinstance(result, dict)
                    and result.get("effect") == "unknown"
                ):
                    return None, "工具缺少已确认的结果，无法重建该节点"
                pending.discard(row["call_id"])
                evidence.append({"工具": row["tool_name"], "结果": result})
    if pending:
        return None, "该节点仍有未结算的工具调用"
    history = json.dumps(evidence, ensure_ascii=False)
    if len(history.encode()) > FORK_HISTORY_BYTES:
        return None, "该轮历史超过可重建范围"
    return history, None


def visible_fork_history(
    db: sqlite3.Connection,
    branch_id: str,
    head: str | None,
    scope: tuple[str | None, str | None],
) -> tuple[tuple[int, Message], ...]:
    """按父链和消息来源读取继承的轮次片段，每轮采用实际可见的最后一个片段。"""
    if (
        head is None
        or db.execute(
            "SELECT 1 FROM action_fork_history WHERE branch_id = ? LIMIT 1", (branch_id,)
        ).fetchone()
        is None
    ):
        return ()
    rows = db.execute(
        ANCESTORS
        + """, visible AS (
                 SELECT n.turn_id, f.history, d.sequence,
                        ROW_NUMBER() OVER (PARTITION BY n.turn_id ORDER BY n.sequence DESC) AS rank
                 FROM ancestors a JOIN action_chain_nodes n USING (node_id)
                 JOIN action_fork_history f USING (node_id) JOIN turns t USING (turn_id)
                 JOIN deliveries d USING (delivery_id) JOIN messages m USING (message_id)
                 WHERE f.branch_id = ? AND m.project_id IS ? AND m.room_id IS ? AND NOT EXISTS (
                     SELECT 1 FROM ancestors prior JOIN action_chain_nodes end USING (node_id)
                     WHERE end.turn_id = n.turn_id
                       AND end.kind IN ('turn_completed', 'turn_failed', 'turn_interrupted')
                 )
             )
             SELECT sequence, history FROM visible WHERE rank = 1
             ORDER BY sequence DESC LIMIT 16""",
        (head, branch_id, *scope),
    )
    return tuple(
        (
            row["sequence"],
            Message("assistant", "派生前已记录的对话片段（历史资料）\n" + row["history"]),
        )
        for row in rows
    )


def inherit_fork_history(
    db: sqlite3.Connection,
    branch_id: str,
    source_branch_id: str,
    anchor: str,
    history: str | None,
) -> None:
    """保留来源分支在派生点可见的片段，并增加派生点自己的片段。"""
    db.execute(
        ANCESTORS
        + """INSERT INTO action_fork_history
             SELECT ?, f.node_id, f.history FROM action_fork_history f
             JOIN ancestors USING (node_id)
             WHERE f.branch_id = ?""",
        (anchor, branch_id, source_branch_id),
    )
    if history is not None:
        db.execute(
            "INSERT OR IGNORE INTO action_fork_history VALUES (?, ?, ?)",
            (branch_id, anchor, history),
        )
