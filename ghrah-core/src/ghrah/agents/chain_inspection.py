"""为 ActionChain 读取经过父链核验的轮次进度与异常诊断。"""

import sqlite3

from ghrah.communication.queries import read_turn
from ghrah.communication.records import RoomAddress, TurnRecord
from ghrah.errors import CoreError
from ghrah.persistence.action_chain_nodes import ActionNodes
from ghrah.persistence.action_chain_record import ActionNode
from ghrah.persistence.agent_events import AgentEvent, branch_cutoff

_FAILED = frozenset(("turn_failed", "turn_interrupted"))
_STEP_LIMIT = 14
_LOG_PAGE = 6000


class ChainInspection:
    """用当前 Branch 的可见前缀限定原轮次及调用账本。"""

    def __init__(self, db: sqlite3.Connection, nodes: ActionNodes) -> None:
        self._db = db
        self._nodes = nodes

    def scope(
        self,
        agent_id: str,
        branch_id: str,
        head_id: str,
        turn_id: str,
        room: RoomAddress | None = None,
        *,
        through: int = 2**63 - 1,
    ) -> tuple[TurnRecord, int, bool]:
        """固定原分支可见位置。派生点以后的回执和结算不能反向补入。"""
        turn = read_turn(self._db, agent_id, turn_id)
        delivery = turn.delivery
        if room is not None and turn.message.room != room:
            raise CoreError("TURN_NOT_FOUND", "轮次不属于当前渠道")
        anchor = self._nodes.prefix_heads(agent_id, head_id).get(delivery.branch_id)
        if anchor is None:
            raise CoreError("TURN_NOT_FOUND", "轮次不属于该分支的历史")
        if not self._db.execute(
            "SELECT 1 FROM agent_events WHERE turn_id=? AND kind='turn_started' AND position<=?",
            (turn_id, through),
        ).fetchone():
            raise CoreError("TURN_NOT_FOUND", "该位置尚未创建轮次")
        clipped = False
        cutoff = min(through, branch_cutoff(self._db, branch_id, delivery.branch_id))
        if delivery.branch_id != branch_id:
            end = self._db.execute(
                "SELECT base_node_id FROM turn_ends WHERE turn_id=? AND position<=?",
                (turn_id, cutoff),
            ).fetchone()
            terminal = self._nodes.node(agent_id, end[0]) if end and end[0] else None
            if not terminal or terminal.turn_id != turn_id or terminal.sequence > anchor.sequence:
                if anchor.turn_id != turn_id:
                    raise CoreError("TURN_NOT_FOUND", "轮次不属于该分支的历史")
                clipped = True
                cutoff = self._db.execute(
                    "SELECT position FROM agent_events WHERE event_id=?", (anchor.event_id,)
                ).fetchone()[0]
        return turn, cutoff, clipped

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
        turn, cutoff, clipped = self.scope(agent_id, branch_id, head_id, turn_id, room)
        delivery = turn.delivery
        upper = cutoff
        if before is not None:
            cursor = self._db.execute(
                "SELECT position FROM agent_events WHERE turn_id=? AND event_id=? AND position<=?",
                (turn_id, before, cutoff),
            ).fetchone()
            if cursor is None:
                raise CoreError("INVALID_ARGUMENT", "轮次步骤游标无效")
            upper = cursor[0] - 1
        steps = tuple(
            AgentEvent(**row)
            for row in self._db.execute(
                """SELECT * FROM agent_events WHERE turn_id=? AND position<=?
               ORDER BY position DESC LIMIT ?""",
                (turn_id, upper, _STEP_LIMIT + 1),
            )
        )
        return turn, {
            "clipped": clipped,
            "state": "clipped" if clipped else delivery.control_state,
            "next_before": steps[_STEP_LIMIT - 1].event_id if len(steps) > _STEP_LIMIT else None,
            "steps": [self._step(event) for event in reversed(steps[:_STEP_LIMIT])],
            "calls": self._call_counts(turn_id, clipped, cutoff),
            "received_count": self._db.execute(
                """SELECT count(*) FROM agent_events r
                WHERE r.turn_id=? AND r.kind='tool_received' AND r.position<=?
                AND NOT EXISTS (SELECT 1 FROM agent_events a WHERE a.turn_id=r.turn_id
                  AND a.call_id=r.call_id AND a.kind='tool_returned' AND a.position<=?)""",
                (turn_id, cutoff, cutoff),
            ).fetchone()[0]
            if not clipped
            else 0,
        }

    def _call_counts(self, turn_id: str, clipped: bool, cutoff: int) -> dict:
        if not clipped:
            row = self._db.execute(
                """SELECT count(*) FILTER (WHERE e.position IS NOT NULL),
                    count(*) FILTER (WHERE c.state='running'),
                    count(*) FILTER (WHERE c.state='pending')
                FROM managed_tool_calls c LEFT JOIN agent_events e
                ON e.turn_id=c.turn_id AND e.call_id=c.call_id AND e.kind='tool_returned'
                WHERE c.turn_id=?""",
                (turn_id,),
            ).fetchone()
            return {"completed": row[0], "running": row[1], "pending": row[2]}
        requested, returned = self._db.execute(
            """SELECT count(*) FILTER (WHERE kind='tool_requested'),
                      count(*) FILTER (WHERE kind='tool_returned')
               FROM agent_events WHERE turn_id=? AND position<=?""",
            (turn_id, cutoff),
        ).fetchone()
        return {"completed": returned, "running": requested - returned, "pending": 0}

    def _step(self, node: AgentEvent) -> dict:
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
            "event_id": node.event_id,
            "position": str(node.position),
            "cause_id": node.cause_id,
            "call_id": node.call_id,
            **self._origin(node),
            "node_id": node.node_id,
            "kind": node.kind,
            "recorded_at": node.recorded_at,
            "tool_name": node.tool_name,
            "error_code": node.error_code,
            "output": output[:360] + ("…" if len(output) > 360 else "") if output else None,
        }

    def _origin(self, event: AgentEvent) -> dict:
        if event.kind.startswith("model_"):
            row = self._db.execute(
                """SELECT i.iteration,i.request_id,
                     (SELECT count(*) FROM model_attempts b JOIN agent_events q
                       ON q.call_id=b.call_id AND q.turn_id=i.turn_id AND q.kind='model_requested'
                       WHERE b.request_id=a.request_id AND q.position<=start.position) AS attempt
                FROM model_attempts a JOIN model_iterations i USING(request_id)
                JOIN agent_events start ON start.turn_id=i.turn_id AND start.call_id=a.call_id
                    AND start.kind='model_requested'
                WHERE i.turn_id=? AND a.call_id=?""",
                (event.turn_id, event.call_id),
            ).fetchone()
        elif event.kind.startswith(("tool_", "input_")):
            row = self._db.execute(
                """SELECT model_step-1 AS iteration,position AS tool_position
                FROM managed_tool_calls WHERE turn_id=? AND call_id=?""",
                (event.turn_id, event.call_id),
            ).fetchone()
        elif event.kind == "message_adopted":
            row = self._db.execute(
                """SELECT iteration,position AS consumption,delivery_id
                FROM delivery_consumptions WHERE turn_id=? AND delivery_id=?""",
                (event.turn_id, event.delivery_id),
            ).fetchone()
        else:
            return {}
        return dict(row) if row else {}

    def failure(self, anchor: ActionNode, branch_id: str, offset: int) -> dict | None:
        """按结算事件的轮次、领取代次和实例分页读取该次异常。"""
        node = self._nodes.settlement(anchor, branch_id)
        if node is None or node.kind not in _FAILED:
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
