"""人类输入的持久登记、答复和原投递续跑。"""

import json
import sqlite3
from collections.abc import Callable
from dataclasses import replace
from time import time
from uuid import uuid4

from ghrah.legacy.ability.records import JsonValue, encode_payload_json, encode_tool_json
from ghrah.legacy.agents.entity.turn_state import ExecutionCheckpoint
from ghrah.legacy.agents.service.ask import ASK_KIND
from ghrah.legacy.communication.queries import read_turn
from ghrah.legacy.communication.records import DeliveryClaim, DeliveryState, RoomAddress, TurnRecord
from ghrah.legacy.communication.turn_control import (
    WAITING_HUMAN_INPUT,
    require_claim,
    resume_checkpoint,
    save_checkpoint,
)
from ghrah.legacy.errors import CoreError
from ghrah.legacy.persistence.database import transaction
from ghrah.legacy.persistence.payload_files import PayloadFiles, saved_limit
from ghrah.legacy.validation import identifier

DEFAULT_WAIT_SECONDS = 24 * 60 * 60
MAX_INPUT_BYTES = 4096
type ResponseNormalizer = Callable[[dict, object], JsonValue]
_REQUESTS = """SELECT h.*, d.agent_id, d.delivery_id, d.state,
                      m.project_id, m.room_id, d.branch_id, c.call_id
               FROM human_input_requests h
               JOIN turns t ON t.turn_id = h.turn_id
               JOIN deliveries d USING (delivery_id)
               LEFT JOIN room_message_links m ON m.message_id = d.message_id
               JOIN managed_tool_calls c
                   ON c.turn_id = h.turn_id AND c.model_step = h.model_step
                                            AND c.position = h.position"""
_SCOPE = "m.project_id IS ? AND m.room_id IS ? AND d.agent_id = ?"


def _payload(value: JsonValue) -> str:
    encoded = encode_tool_json(value)
    if len(encoded.encode("utf-8")) > MAX_INPUT_BYTES:
        raise CoreError("INVALID_ARGUMENT", "问题或审批决定超过大小限制")
    return encoded


class HumanInputs:
    """以原工具逻辑调用为续点，每个请求只提交一次终态。"""

    def __init__(self, db: sqlite3.Connection) -> None:
        self._db = db

    def wait(
        self,
        claim: DeliveryClaim,
        step: int,
        position: int,
        binding_id: str,
        head: str,
        checkpoint: ExecutionCheckpoint,
        *,
        kind: str,
        prompt: dict,
    ) -> TurnRecord:
        """在工具取得启动资格前原子登记请求与暂停检查点。"""
        payload = _payload(prompt)
        key = (claim.turn.turn_id, step, position)
        with transaction(self._db) as db:
            turn = require_claim(db, claim)
            call = db.execute(
                """SELECT state, binding_id FROM managed_tool_calls
                   WHERE turn_id = ? AND model_step = ? AND position = ?""",
                key,
            ).fetchone()
            if (
                checkpoint.iterations != step
                or call is None
                or tuple(call) != ("pending", binding_id)
            ):
                raise CoreError("STALE_DELIVERY", "工具调用已失去登记资格")
            previous = db.execute(
                """SELECT kind, prompt, status,request_id FROM human_input_requests
                   WHERE turn_id = ? AND model_step = ? AND position = ?""",
                key,
            ).fetchone()
            request_id = previous["request_id"] if previous else uuid4().hex
            if previous is None:
                db.execute(
                    """INSERT INTO human_input_requests
                       (request_id, turn_id, model_step, position, kind, prompt, expires_at, status)
                       VALUES (?, ?, ?, ?, ?, ?, ?, 'pending')""",
                    (request_id, *key, kind, payload, int(time()) + DEFAULT_WAIT_SECONDS),
                )
            elif tuple(previous)[:3] != (kind, payload, "pending"):
                raise CoreError("IDEMPOTENCY_CONFLICT", "原工具调用已有不同的等待记录")
            save_checkpoint(
                db,
                turn,
                head,
                replace(checkpoint, waiting_id=request_id).encode(),
                WAITING_HUMAN_INPUT,
            )
            return read_turn(db, turn.delivery.agent_id, turn.turn_id)

    def result(
        self, turn_id: str, step: int, position: int, *, kind: str
    ) -> dict[str, JsonValue] | None:
        """为原逻辑调用回读已提交的结果。"""
        row = self._db.execute(
            """SELECT request_id, status, response FROM human_input_requests
               WHERE turn_id = ? AND model_step = ? AND position = ?
                 AND kind = ? AND status != 'pending'""",
            (turn_id, step, position, kind),
        ).fetchone()
        if row is None:
            return None
        value = {"request_id": row["request_id"], "status": row["status"]}
        if row["response"] is not None:
            value["response"] = json.loads(row["response"])
        return value

    def decision(self, turn_id: str, step: int, position: int, *, kind: str) -> dict | None:
        """回读原逻辑调用已结算的决定、冻结计划和截止时间。"""
        row = self._db.execute(
            """SELECT status, prompt, response, expires_at FROM human_input_requests
               WHERE turn_id = ? AND model_step = ? AND position = ?
                 AND kind = ? AND status != 'pending'""",
            (turn_id, step, position, kind),
        ).fetchone()
        if row is None:
            return None
        return {
            "status": row["status"],
            "prompt": json.loads(row["prompt"]),
            "response": json.loads(row["response"]) if row["response"] is not None else None,
            "expires_at": row["expires_at"],
        }

    def pending(
        self, room: RoomAddress, turn_ids: tuple[str, ...], *, kind: str
    ) -> dict[str, dict]:
        """只投影同一 Room 当前页的待答问题。"""
        return {
            row["turn_id"]: {
                "request_id": row["request_id"],
                "expires_at": row["expires_at"],
                "prompt": json.loads(row["prompt"]),
            }
            for row in self._db.execute(
                _REQUESTS
                + """ WHERE m.project_id = ? AND m.room_id = ? AND h.kind = ?
                                AND h.status = 'pending'
                                AND h.turn_id IN (SELECT value FROM json_each(?))""",
                (room.project_id, room.room_id, kind, json.dumps(turn_ids)),
            )
        }

    def latest(self, agent_id: str, branch_id: str, turn_id: str, *, kind: str) -> dict:
        """读取指定独立分支轮次最近一次请求及其原工具调用标识。"""
        identifier(turn_id, "轮次")
        identifier(branch_id, "分支")
        row = self._db.execute(
            _REQUESTS
            + f""" WHERE h.turn_id = ? AND h.kind = ? AND {_SCOPE} AND d.branch_id = ?
                   ORDER BY h.model_step DESC, h.position DESC LIMIT 1""",
            (turn_id, kind, None, None, agent_id, branch_id),
        ).fetchone()
        if row is None:
            raise CoreError("NOT_FOUND", "该独立分支没有此人类输入请求")
        return {
            **{
                key: row[key]
                for key in ("request_id", "turn_id", "call_id", "status", "expires_at")
            },
            "prompt": json.loads(row["prompt"]),
        }

    def respond(
        self,
        room: RoomAddress | None,
        agent_id: str,
        branch_id: str | None,
        request_id: str,
        response: object,
        *,
        kind: str,
        normalize: ResponseNormalizer,
        turn_id: str | None = None,
    ) -> tuple[dict, bool]:
        """按请求地址与原消息渠道结算，重复提交返回原结果。"""
        identifier(request_id, "人类输入请求")
        if room is None or branch_id is not None:
            identifier(branch_id, "分支")
        if room is None or turn_id is not None:
            identifier(turn_id, "轮次")
        scope = (room.project_id, room.room_id) if room is not None else (None, None)
        with transaction(self._db):
            row = self._db.execute(
                _REQUESTS
                + f""" WHERE h.request_id = ? AND h.kind = ? AND {_SCOPE}
                           AND (? IS NULL OR d.branch_id = ?)
                           AND (? IS NULL OR h.turn_id = ?)""",
                (request_id, kind, *scope, agent_id, branch_id, branch_id, turn_id, turn_id),
            ).fetchone()
            if row is None:
                raise CoreError("NOT_FOUND", "该渠道或分支没有此人类输入请求")
            current = row["status"]
            if current in ("expired", "orphaned"):
                return {"request_id": request_id, "status": current}, False
            if current == "pending" and row["expires_at"] <= time():
                status = self._finish(row, "expired")
                return {"request_id": request_id, "status": status}, True
            status = "cancelled" if response is None else "responded"
            value = None
            if response is not None:
                normalized = normalize(json.loads(row["prompt"]), response)
                if kind == ASK_KIND:
                    value = encode_payload_json(normalized)
                    raw = value.encode()
                    limit = (
                        saved_limit(self._db, row["turn_id"], row["model_step"]) or MAX_INPUT_BYTES
                    )
                    if len(raw) > limit and row["response"] != value:
                        files = PayloadFiles(self._db, agent_id, row["branch_id"])
                        value = encode_payload_json(
                            files.reference(raw, persist=current == "pending")
                        )
                else:
                    value = _payload(normalized)
            if current != "pending":
                if (current, row["response"]) != (status, value):
                    raise CoreError("IDEMPOTENCY_CONFLICT", "该请求已有另一答复")
                return {"request_id": request_id, "status": current}, False
            status = self._finish(row, status, value)
            return {"request_id": request_id, "status": status}, True

    def maintain(self, *, recover: bool = False) -> None:
        """定期结算到期请求，启动时一并检查剩余等待的续点。"""
        now = int(time())
        rows = self._db.execute(
            _REQUESTS + " WHERE h.status = 'pending' AND (? OR h.expires_at <= ?)",
            (recover, now),
        ).fetchall()
        if not rows:
            return
        with transaction(self._db):
            for row in rows:
                if row["expires_at"] <= now:
                    self._finish(row, "expired")
                else:
                    self._check_wait(row)

    def _check_wait(self, row: sqlite3.Row) -> bool:
        turn = read_turn(self._db, row["agent_id"], row["turn_id"])
        delivery = turn.delivery
        if delivery.state == DeliveryState.PAUSED and delivery.error == WAITING_HUMAN_INPUT:
            try:
                resume_checkpoint(self._db, turn)
            except CoreError as exc:
                self._db.execute(
                    """UPDATE deliveries SET state = 'interrupted', error = ?,
                              finished_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                       WHERE delivery_id = ?""",
                    (exc.code, delivery.delivery_id),
                )
            else:
                return True
        self._db.execute(
            "UPDATE human_input_requests SET status = 'orphaned' WHERE request_id = ?",
            (row["request_id"],),
        )
        return False

    def _finish(self, row: sqlite3.Row, status: str, response: str | None = None) -> str:
        if not self._check_wait(row):
            return "orphaned"
        self._db.execute(
            """UPDATE human_input_requests SET status = ?, response = ?
               WHERE request_id = ? AND status = 'pending'""",
            (status, response, row["request_id"]),
        )
        self._db.execute(
            """UPDATE deliveries SET state = CASE WHEN EXISTS(
                SELECT 1 FROM turn_pauses p WHERE p.delivery_id=deliveries.delivery_id
                AND p.generation=deliveries.execution_generation AND p.held=1)
                THEN 'paused' ELSE 'resume_queued' END,error=NULL WHERE delivery_id=?""",
            (row["delivery_id"],),
        )
        return status
