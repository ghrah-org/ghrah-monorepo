"""为 ActionChain 读取经过父链核验的轮次进度与异常诊断。"""

import sqlite3
from itertools import islice

from ghrah_core.legacy.communication.queries import read_turn
from ghrah_core.legacy.communication.records import RoomAddress, TurnRecord
from ghrah_core.legacy.errors import CoreError
from ghrah_core.legacy.persistence.action_chain_nodes import ActionNodes
from ghrah_core.legacy.persistence.action_chain_record import ActionNode

TERMINAL = frozenset(("turn_completed", "turn_failed", "turn_interrupted"))
_FAILED = frozenset(("turn_failed", "turn_interrupted"))
_STEP_LIMIT = 14
_LOG_PAGE = 6000


class ChainInspection:
    """用当前 Branch 的可见前缀限定原轮次及调用账本。"""

    def __init__(self, db: sqlite3.Connection, nodes: ActionNodes) -> None:
        self._db = db
        self._nodes = nodes

    def turn(
        self,
        agent_id: str,
        branch_id: str,
        head_id: str,
        turn_id: str,
        room: RoomAddress | None,
        before: str | None,
    ) -> tuple[TurnRecord, dict]:
        """读取轮次状态及其可见步骤，派生分支仅返回分叉之前的结果。"""
        turn = read_turn(self._db, agent_id, turn_id)
        delivery = turn.delivery
        if room is not None and turn.message.room != room:
            raise CoreError("TURN_NOT_FOUND", "轮次不属于当前渠道")
        anchor = self._nodes.prefix_heads(agent_id, head_id).get(delivery.branch_id)
        if anchor is None:
            raise CoreError("TURN_NOT_FOUND", "轮次不属于该分支的历史")
        terminal = self._nodes.node(agent_id, f"end-{delivery.delivery_id}")
        at = terminal if terminal and terminal.sequence <= anchor.sequence else anchor
        inherited = delivery.branch_id != branch_id
        clipped = inherited and at.kind not in TERMINAL
        own_anchor = at.turn_id == turn_id
        if inherited and not own_anchor:
            raise CoreError("TURN_NOT_FOUND", "轮次不属于该分支的历史")
        if before is not None:
            cursor = self._nodes.node(agent_id, before)
            if cursor is None or cursor.turn_id != turn_id or cursor.sequence > at.sequence:
                raise CoreError("INVALID_ARGUMENT", "轮次步骤游标无效")
        else:
            cursor = None
        head = cursor.parent_node_id if cursor else at.node_id
        steps = (
            list(islice(self._steps(agent_id, head, turn_id), _STEP_LIMIT + 1))
            if own_anchor
            else []
        )
        calls = self._call_counts(turn_id, clipped, agent_id, at.node_id, own_anchor)
        return turn, {
            "clipped": clipped,
            "state": "clipped" if clipped else delivery.control_state,
            "next_before": steps[_STEP_LIMIT - 1].node_id if len(steps) > _STEP_LIMIT else None,
            "steps": [self._step(node) for node in reversed(steps[:_STEP_LIMIT])],
            "calls": calls,
        }

    def _steps(self, agent_id: str, head: str | None, turn_id: str):
        # 同一分支的轮次串行。仍要跨过本轮内产生的配置和摘要节点。
        for node in self._nodes.ancestors(agent_id, head):
            if node.turn_id not in (turn_id, None):
                break
            if node.turn_id == turn_id:
                yield node
            if node.kind in ("turn_started", "root"):
                break

    def _call_counts(
        self, turn_id: str, clipped: bool, agent_id: str, head: str, own_anchor: bool
    ) -> dict:
        if not own_anchor:
            return {"completed": 0, "running": 0, "pending": 0}
        if not clipped:
            row = self._db.execute(
                """SELECT COUNT(*) AS total, COUNT(*) FILTER (WHERE state = 'returned'),
                          COUNT(*) FILTER (WHERE state = 'running')
                   FROM managed_tool_calls WHERE turn_id = ?""",
                (turn_id,),
            ).fetchone()
            if row[0]:
                return {"completed": row[1], "running": row[2], "pending": row[0] - row[1] - row[2]}
        requests, returns = set(), set()
        for node in self._steps(agent_id, head, turn_id):
            if node.kind == "tool_requested":
                requests.add(node.call_id)
            if node.kind == "tool_returned":
                returns.add(node.call_id)
        return {"completed": len(returns), "running": len(requests - returns), "pending": 0}

    def _step(self, node: ActionNode) -> dict:
        output = None
        if node.kind == "model_replied":
            row = self._db.execute(
                "SELECT text FROM action_model_replies WHERE node_id = ?", (node.node_id,)
            ).fetchone()
            output = row[0] if row else None
        if node.kind == "tool_returned":
            row = self._db.execute(
                """SELECT result FROM managed_tool_calls WHERE turn_id = ? AND call_id = ?
                   AND state = 'returned' AND execution_generation <= ? AND error_code IS ?""",
                (node.turn_id, node.call_id, node.execution_generation, node.error_code),
            ).fetchone()
            output = row[0] if row else None
        return {
            "node_id": node.node_id,
            "kind": node.kind,
            "recorded_at": node.recorded_at,
            "tool_name": node.tool_name,
            "error_code": node.error_code,
            "output": output[:360] + ("…" if len(output) > 360 else "") if output else None,
        }

    def failure(self, node: ActionNode, offset: int) -> dict | None:
        """按终态节点的轮次、领取代次和实例分页读取该次异常。"""
        if node.kind not in _FAILED:
            return None
        row = self._db.execute(
            """SELECT details FROM turn_failure_logs
               WHERE turn_id = ? AND generation = ? AND instance_id = ?""",
            (node.turn_id, node.execution_generation, node.instance_id),
        ).fetchone()
        text = row[0] if row else node.error_code or ""
        if type(offset) is not int or not 0 <= offset <= len(text):
            raise CoreError("INVALID_ARGUMENT", "异常日志游标无效")
        next_offset = offset + _LOG_PAGE
        return {
            "text": text[offset:next_offset],
            "captured": row is not None,
            "next_offset": next_offset if next_offset < len(text) else None,
        }
