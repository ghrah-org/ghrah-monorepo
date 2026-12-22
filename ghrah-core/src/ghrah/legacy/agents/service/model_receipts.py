"""按物理尝试收存模型输出，按逻辑请求选择唯一采用的回执。"""

import json
import sqlite3
from dataclasses import asdict

from ghrah.legacy.agents.entity.model_usage import MeteredReply, TokenUsage
from ghrah.legacy.agents.entity.turn_state import ToolCall
from ghrah.legacy.agents.service.model_usage import ModelUsage
from ghrah.legacy.communication.records import DeliveryClaim
from ghrah.legacy.communication.turn_control import require_claim, require_head
from ghrah.legacy.errors import CoreError
from ghrah.legacy.persistence.database import transaction

type Answer = str | ToolCall | MeteredReply


def _encode(answer: Answer, call_id: str) -> str:
    if isinstance(answer, MeteredReply) and answer.call_id != call_id:
        raise CoreError("INVALID_MODEL_OUTPUT", "模型回执与请求标识不符")
    if not isinstance(answer, (MeteredReply, ToolCall, str)):
        raise CoreError("INVALID_MODEL_OUTPUT", "模型回执格式无效")
    try:
        data = answer if isinstance(answer, str) else asdict(answer)
        return json.dumps(data, sort_keys=True, allow_nan=False)
    except (ValueError, TypeError) as exc:
        raise CoreError("INVALID_MODEL_OUTPUT", "无法保存模型回执") from exc


def decode_answer(payload: str) -> Answer:
    """还原原始回复和按模型声明排列的调用。"""
    value = json.loads(payload)
    if isinstance(value, str):
        return value
    if "tool_calls" not in value:
        return ToolCall(**value)
    value["tool_calls"] = tuple(ToolCall(**item) for item in value["tool_calls"])
    if value["usage"] is not None:
        value["usage"] = TokenUsage(**value["usage"])
    return MeteredReply(**value)


def receive(db: sqlite3.Connection, claim: DeliveryClaim, call_id: str, answer: Answer) -> None:
    """只接受本次领取实际派发过的尝试。重送不重新计费或写状态节点。"""
    payload = _encode(answer, call_id)
    with transaction(db):
        require_claim(db, claim)
        row = db.execute(
            """SELECT a.request_id,a.status,r.payload FROM model_attempts a
            JOIN model_iterations i USING(request_id) LEFT JOIN model_receipts r USING(call_id)
            WHERE i.turn_id=? AND a.call_id=? AND a.instance_id=? AND a.generation=?""",
            (
                claim.turn.turn_id,
                call_id,
                claim.run.instance_id,
                claim.turn.delivery.execution_generation,
            ),
        ).fetchone()
        if row is None or (row["payload"] is None and row["status"] != "dispatched"):
            raise CoreError("STALE_DELIVERY", "回执不属于本次派发")
        if row["payload"] is not None:
            if row["payload"] != payload:
                raise CoreError("IDEMPOTENCY_CONFLICT", "同一次模型尝试返回了不同内容")
            return
        db.execute(
            "INSERT INTO model_receipts(request_id,call_id,payload) VALUES(?,?,?)",
            (row["request_id"], call_id, payload),
        )
        if isinstance(answer, MeteredReply):
            ModelUsage(db).record(claim, answer)
        db.execute("UPDATE model_attempts SET status='replied' WHERE call_id=?", (call_id,))


def pending(
    db: sqlite3.Connection, claim: DeliveryClaim, iteration: int, head: str, *, managed: bool
) -> tuple[str, Answer] | None:
    """优先恢复已收存的回复，不为同一个请求再次派发。"""
    row = db.execute(
        """SELECT r.call_id,r.payload,i.managed,i.state_node_id FROM model_iterations i
        JOIN model_receipts r USING(request_id)
        WHERE i.turn_id=? AND i.iteration=? AND NOT EXISTS(
            SELECT 1 FROM model_receipts s WHERE s.request_id=i.request_id AND s.adopted=1)
        ORDER BY r.rowid LIMIT 1""",
        (claim.turn.turn_id, iteration),
    ).fetchone()
    if not row:
        return None
    if bool(row["managed"]) != managed or row["state_node_id"] != head:
        raise CoreError("MODEL_CONFIGURATION_UNAVAILABLE", "已收存回复要求原迭代协议和分支头")
    return row["call_id"], decode_answer(row["payload"])


def select_receipt(
    db: sqlite3.Connection,
    claim: DeliveryClaim,
    iteration: int,
    head: str,
    call_id: str,
    answer: Answer,
) -> None:
    """由采用事务调用，确保请求、输入版本和待采用内容完全匹配。"""
    if require_claim(db, claim).delivery.pause_mode:
        raise CoreError("STALE_RECEIPT", "暂停期间不能采用模型结果")
    require_head(db, claim.turn.delivery.branch_id, head)
    if (
        db.execute(
            """UPDATE model_receipts SET adopted=1 WHERE call_id=? AND payload=?
          AND request_id=(SELECT request_id FROM model_iterations
              WHERE turn_id=? AND iteration=? AND state_node_id=?)
          AND NOT EXISTS(SELECT 1 FROM model_receipts s
              WHERE s.request_id=model_receipts.request_id AND s.adopted=1)""",
            (call_id, _encode(answer, call_id), claim.turn.turn_id, iteration, head),
        ).rowcount
        != 1
    ):
        raise CoreError("STALE_RECEIPT", "模型回执已采用或与当前迭代不符")
