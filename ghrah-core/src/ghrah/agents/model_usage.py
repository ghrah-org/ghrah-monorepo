"""持久化模型回执的用量，在 Core 内按 Agent 和 Room 汇总。"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from time import time
from typing import TYPE_CHECKING

from ghrah.agents.turn_state import ToolCall
from ghrah.communication.records import DeliveryClaim, TurnRecord
from ghrah.errors import CoreError
from ghrah.persistence.action_chain_nodes import ActionNodes
from ghrah.persistence.database import read_snapshot, write_scope

if TYPE_CHECKING:
    from ghrah.agents.action_chain import ActionChains

MAX_TOKEN_COUNT = 2**31 - 1
WINDOW_SECONDS = {"24h": 86_400, "7d": 7 * 86_400, "all": 0}
TOTALS = """
    COUNT(*) AS calls, COUNT(input_tokens) AS measured_calls,
    SUM(input_tokens) AS input_tokens, SUM(output_tokens) AS output_tokens,
    SUM(cache_read_tokens) AS cache_read_tokens, SUM(cache_write_tokens) AS cache_write_tokens,
    COUNT(cache_read_tokens) AS cache_read_calls, COUNT(cache_write_tokens) AS cache_write_calls
"""


def token_count(value: object) -> int | None:
    """只接受有界的非负整数计量，保留显式零值。"""
    return value if type(value) is int and 0 <= value <= MAX_TOKEN_COUNT else None


@dataclass(frozen=True, slots=True)
class TokenUsage:
    """单次调用的计量，缓存字段为输入的拆分。"""

    input_tokens: int
    output_tokens: int
    cache_read_tokens: int | None = None
    cache_write_tokens: int | None = None

    @classmethod
    def from_wire(cls, value: object) -> TokenUsage | None:
        """校验工作进程返回的计量字段，缺项时保留无计量的回执。"""
        if not isinstance(value, dict):
            return None
        input_tokens = token_count(value.get("input_tokens"))
        output_tokens = token_count(value.get("output_tokens"))
        if input_tokens is None or output_tokens is None:
            return None
        return cls(
            input_tokens,
            output_tokens,
            token_count(value.get("cache_read_tokens")),
            token_count(value.get("cache_write_tokens")),
        )


@dataclass(frozen=True, slots=True)
class MeteredReply:
    """受信模型端口回执，可同时携带计量和输出失败原因。"""

    call_id: str
    endpoint: str | None
    model: str | None
    text: str | None
    error: str | None
    usage: TokenUsage | None
    tool_calls: tuple[ToolCall, ...] = ()
    diagnostic: str | None = None


class ModelUsage:
    """用稳定调用 ID 保存已收到的回执，缺少计量的回执也保留。"""

    def __init__(self, db: sqlite3.Connection) -> None:
        self._db = db

    def reply_text(self, node_id: str) -> str | None:
        """读取节点已持久化的可见模型文字，冷热节点共用。"""
        row = self._db.execute(
            "SELECT text FROM action_model_replies WHERE node_id = ?", (node_id,)
        ).fetchone()
        return row[0] if row is not None else None

    def record(self, claim: DeliveryClaim, reply: MeteredReply) -> None:
        """记录对话模型回执和它实际占用的领取代次。"""
        delivery = claim.turn.delivery
        self._record(
            claim.turn, reply, "dialogue", delivery.execution_generation, delivery.branch_id
        )

    def record_reply(
        self,
        chains: ActionChains,
        claim: DeliveryClaim,
        head: str,
        answer: str | ToolCall | MeteredReply,
        call_id: str,
    ) -> str:
        """将用量、可见回复与模型回执节点作为一次提交写入。"""
        with write_scope(self._db):
            failure = None
            if isinstance(answer, MeteredReply):
                if answer.call_id != call_id:
                    raise CoreError("INVALID_MODEL_OUTPUT", "模型回执与请求标识不符")
                # 已收存的物理尝试按派发代次计量。直接调用的模型端口在此登记。
                stored = self._db.execute(
                    "SELECT adopted FROM model_receipts WHERE call_id=?", (call_id,)
                ).fetchone()
                if stored is None:
                    self.record(claim, answer)
                elif not stored[0]:
                    raise CoreError("STALE_RECEIPT", "模型回执尚未选定")
                failure = answer.error
                visible = answer.text or "\n".join(
                    dict.fromkeys(call.visible_text for call in answer.tool_calls)
                )
            else:
                visible = answer.visible_text if isinstance(answer, ToolCall) else answer
            node_id = chains.step(
                claim, "model_replied", expected_head=head, call_id=call_id, error_code=failure
            )
            if failure is None:
                if not isinstance(visible, str):
                    raise CoreError("INVALID_MODEL_OUTPUT", "模型未提供可采用的内容")
                try:
                    self._db.execute(
                        "INSERT INTO action_model_replies VALUES (?, ?)", (node_id, visible)
                    )
                except UnicodeError as exc:
                    raise CoreError("INVALID_REPLY", "回复编码无效") from exc
        return node_id

    def record_compaction(
        self, through: TurnRecord, reply: MeteredReply, *, branch_id: str
    ) -> None:
        """记录压缩调用的用量，分支压缩归于实际发起压缩的分支。"""
        self._record(through, reply, "compaction", 0, branch_id)

    def _record(
        self,
        turn: TurnRecord,
        reply: MeteredReply,
        purpose: str,
        execution_generation: int,
        branch_id: str,
    ) -> None:
        usage = reply.usage
        self._db.execute(
            """
            INSERT INTO model_usage (
                call_id, agent_id, turn_id, room_id, endpoint, model, purpose,
                recorded_at, input_tokens, output_tokens, cache_read_tokens, cache_write_tokens,
                execution_generation, branch_id
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(call_id) DO NOTHING
            """,
            (
                reply.call_id,
                turn.delivery.agent_id,
                turn.turn_id,
                turn.message.room.room_id if turn.message.room else None,
                reply.endpoint,
                reply.model,
                purpose,
                int(time()),
                usage.input_tokens if usage else None,
                usage.output_tokens if usage else None,
                usage.cache_read_tokens if usage else None,
                usage.cache_write_tokens if usage else None,
                execution_generation,
                branch_id,
            ),
        )

    def for_branch(self, branch_id: str) -> dict[str, dict]:
        """按调用用途读出分支实际消耗，保留供应商未回传的计量缺项。"""
        rows = self._db.execute(
            f"""SELECT purpose, {TOTALS} FROM model_usage
                WHERE branch_id = ? GROUP BY purpose""",
            (branch_id,),
        )
        return {
            row["purpose"]: {key: row[key] for key in row.keys() if key != "purpose"}
            for row in rows
        }

    def visible(self, agent_id: str, head: str | None, turn_id: str | None = None) -> dict:
        """按调用标识统计父链可见的对话回执及分支已采用的摘要回执。"""
        with read_snapshot(self._db):
            prefixes = ActionNodes(self._db).prefix_heads(agent_id, head)
            bounds = json.dumps({key: node.sequence for key, node in prefixes.items()})
            totals = self._db.execute(
                f"""WITH bounds AS (SELECT key AS branch_id, value AS sequence FROM json_each(?))
                    SELECT {TOTALS} FROM model_usage
                    WHERE agent_id = ? AND call_id IN (
                        SELECT n.call_id FROM bounds b JOIN action_chain_nodes n USING (branch_id)
                        WHERE n.sequence <= b.sequence AND (
                            n.kind = 'model_replied' AND (? IS NULL OR n.turn_id = ?)
                            OR n.kind = 'summary_adopted' AND ? IS NULL
                        )
                        UNION ALL
                        SELECT r.call_id FROM bounds b
                        JOIN action_archive_model_receipts r USING (branch_id)
                        WHERE r.sequence <= b.sequence AND (? IS NULL OR r.turn_id = ?)
                    )""",
                (bounds, agent_id, turn_id, turn_id, turn_id, turn_id, turn_id),
            ).fetchone()
        return dict(totals)

    def summary(self, agent_id: str, window: str, room_id: str | None) -> dict:
        """汇总选定 Agent 与 Room 的回执，并返回最多二十个端点分组。"""
        if not isinstance(window, str) or window not in WINDOW_SECONDS:
            raise CoreError("INVALID_ARGUMENT", "未知 Token 统计窗口")
        now = int(time())
        cutoff = now - WINDOW_SECONDS[window] if window != "all" else 0
        where = "WHERE agent_id = ? AND recorded_at >= ?"
        values = (agent_id, cutoff)
        if room_id is not None:
            where += " AND room_id = ?"
            values += (room_id,)
        totals = self._db.execute(f"SELECT {TOTALS} FROM model_usage {where}", values).fetchone()
        groups = self._db.execute(
            f"""SELECT endpoint, model, {TOTALS} FROM model_usage {where}
                GROUP BY endpoint, model ORDER BY calls DESC, endpoint, model LIMIT 21""",
            values,
        ).fetchall()
        rooms = self._db.execute(
            """SELECT room_id FROM model_usage WHERE agent_id = ? AND room_id IS NOT NULL
               GROUP BY room_id ORDER BY MAX(recorded_at) DESC, room_id LIMIT 51""",
            (agent_id,),
        ).fetchall()
        return {
            "window": window,
            "room_id": room_id,
            "totals": dict(totals),
            "models": [dict(row) for row in groups[:20]],
            "models_truncated": len(groups) > 20,
            "rooms": [row["room_id"] for row in rooms[:50]],
            "rooms_truncated": len(rooms) > 50,
        }
