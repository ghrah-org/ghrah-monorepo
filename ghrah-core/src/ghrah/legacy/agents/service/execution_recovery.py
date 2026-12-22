"""用固定迭代和已提交的回执恢复意外退出的执行。"""

import sqlite3

from ghrah.legacy.agents.entity.model_usage import MeteredReply
from ghrah.legacy.agents.entity.turn_state import ExecutionCheckpoint
from ghrah.legacy.agents.service.model_receipts import decode_answer
from ghrah.legacy.communication.queries import read_turn
from ghrah.legacy.communication.turn_control import save_checkpoint
from ghrah.legacy.errors import CoreError


def recover_executions(db: sqlite3.Connection) -> None:
    """在收回旧实例前，只为可确认进度的原投递建立续点。"""
    rows = db.execute("""SELECT d.agent_id,d.delivery_id,b.head_node_id,i.* FROM deliveries d
          JOIN turns t USING(delivery_id) JOIN action_chain_branches b USING(branch_id)
          JOIN model_iterations i ON i.turn_id=t.turn_id
          WHERE d.state='processing' AND i.iteration=(
              SELECT max(iteration) FROM model_iterations WHERE turn_id=t.turn_id)""").fetchall()
    for row in rows:
        try:
            state = _checkpoint(db, row)
        except CoreError:
            continue
        if state is None:
            continue
        turn = read_turn(db, row["agent_id"], row["turn_id"])
        save_checkpoint(db, turn, row["head_node_id"], state.encode(), None)
        if not turn.delivery.pause_mode:
            db.execute(
                "UPDATE deliveries SET state='resume_queued' WHERE delivery_id=?",
                (row["delivery_id"],),
            )


def _checkpoint(db: sqlite3.Connection, row: sqlite3.Row) -> ExecutionCheckpoint | None:
    state = ExecutionCheckpoint.decode(row["checkpoint"])
    receipt = db.execute(
        """SELECT r.payload,r.adopted,e.node_id FROM model_receipts r
        LEFT JOIN agent_events e ON e.call_id=r.call_id AND e.turn_id=? AND e.kind='model_replied'
        WHERE r.request_id=? ORDER BY r.adopted DESC,r.rowid LIMIT 1""",
        (row["turn_id"], row["request_id"]),
    ).fetchone()
    if not receipt or not receipt["adopted"]:
        if not receipt:
            attempt = db.execute(
                """SELECT status FROM model_attempts WHERE request_id=?
                ORDER BY rowid DESC LIMIT 1""",
                (row["request_id"],),
            ).fetchone()
            if not attempt or attempt[0] != "prepared":
                return None
        return state if row["head_node_id"] == row["state_node_id"] else None

    # 已采用的模型决定只能沿原批次已采用的工具结果继续。
    last = db.execute(
        """SELECT e.node_id FROM managed_tool_calls c JOIN agent_events e
        ON e.turn_id=c.turn_id AND e.call_id=c.call_id AND e.kind='tool_returned'
        WHERE c.decision_node_id=? ORDER BY e.position DESC LIMIT 1""",
        (receipt["node_id"],),
    ).fetchone()
    expected = last[0] if last else receipt["node_id"]
    if not expected or expected != row["head_node_id"]:
        return None
    answer = decode_answer(receipt["payload"])
    state.iterations += 1
    if isinstance(answer, str):
        state.reply = answer
    elif isinstance(answer, MeteredReply):
        if answer.error:
            return None
        if not answer.tool_calls:
            state.reply = answer.text
    return state
