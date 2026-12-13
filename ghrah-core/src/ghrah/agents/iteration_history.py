"""由固定输入和带位置的回执重建一次逻辑请求，绝不读取实时工具目录。"""

import json
import sqlite3

from ghrah.agents.model_tool_wire import input_wire
from ghrah.agents.turn_contracts import TurnToolPolicy
from ghrah.agents.turn_state import ExecutionCheckpoint
from ghrah.errors import CoreError


def _attempts(db: sqlite3.Connection, request: str, cutoff: int) -> list[dict]:
    rows = db.execute(
        """
        SELECT a.call_id,a.instance_id,a.generation,q.position,
               sent.position AS dispatched, stopped.position AS interrupted,
               got.position AS received, done.position AS resolved,done.node_id,
               done.error_code, r.payload
        FROM model_attempts a JOIN model_iterations i USING(request_id)
        JOIN agent_events q ON q.turn_id=i.turn_id AND q.call_id=a.call_id
            AND q.kind='model_requested'
        LEFT JOIN agent_events sent ON sent.turn_id=i.turn_id AND sent.call_id=a.call_id
            AND sent.kind='model_dispatched' AND sent.position<=:cut
        LEFT JOIN agent_events stopped ON stopped.turn_id=i.turn_id AND stopped.call_id=a.call_id
            AND stopped.kind='model_interrupted' AND stopped.position<=:cut
        LEFT JOIN agent_events got ON got.turn_id=i.turn_id AND got.call_id=a.call_id
            AND got.kind='model_received' AND got.position<=:cut
        LEFT JOIN agent_events done ON done.turn_id=i.turn_id AND done.call_id=a.call_id
            AND done.kind='model_replied' AND done.position<=:cut
        LEFT JOIN model_receipts r ON r.call_id=got.call_id
        WHERE a.request_id=:request AND q.position<=:cut ORDER BY q.position
        """,
        {"request": request, "cut": cutoff},
    )
    attempts = []
    for row in rows:
        item = dict(row)
        payload = item.pop("payload")
        if item["received"] and payload is None:
            raise CoreError("HISTORY_UNAVAILABLE", "模型回执内容缺失")
        reply = json.loads(payload) if payload is not None else None
        if isinstance(reply, dict):
            reply.pop("diagnostic", None)
        item["receipt"] = reply
        item["status"] = next(
            (
                k
                for k in ("resolved", "received", "interrupted", "dispatched")
                if item[k] is not None
            ),
            "prepared",
        )
        attempts.append(item)
    return attempts


def calls_at(
    db: sqlite3.Connection,
    turn_id: str,
    cutoff: int,
    *,
    step: int | None = None,
    clipped: bool = False,
) -> list[dict]:
    """只投影已登记的声明和截止前的派发、收存与采用事实。"""
    rows = db.execute(
        """
        SELECT c.model_step,c.position,c.decision_node_id,c.call_id,c.tool_name,c.binding_id,
            c.tool_ref,c.target_ref,started.position AS dispatched,
            started.execution_generation AS generation,got.position AS received,
            done.position AS adopted,done.node_id,got.error_code,
            CASE WHEN got.position IS NOT NULL THEN c.effect_state END AS effect,
            CASE WHEN got.position IS NOT NULL THEN c.result END AS result
        FROM managed_tool_calls c JOIN agent_events model ON model.node_id=c.decision_node_id
        LEFT JOIN agent_events started ON started.turn_id=c.turn_id AND started.call_id=c.call_id
            AND started.kind='tool_requested' AND started.position<=:cut
        LEFT JOIN agent_events got ON got.turn_id=c.turn_id AND got.call_id=c.call_id
            AND got.kind='tool_received' AND got.position<=:cut
        LEFT JOIN agent_events done ON done.turn_id=c.turn_id AND done.call_id=c.call_id
            AND done.kind='tool_returned' AND done.position<=:cut
        WHERE c.turn_id=:turn AND model.position<=:cut AND (:step IS NULL OR c.model_step=:step)
        ORDER BY c.model_step,c.position
        """,
        {"turn": turn_id, "cut": cutoff, "step": step},
    )
    result = []
    for row in rows:
        item = dict(row)
        for key in ("tool_ref", "target_ref", "result"):
            if item[key] is not None:
                item[key] = json.loads(item[key])
        if clipped and not item["adopted"]:
            item.update(result=None, effect=None, error_code=None, status="clipped")
        else:
            item["status"] = next(
                (k for k in ("adopted", "received", "dispatched") if item[k]), "planned"
            )
        result.append(item)
    return result


def iteration_at(
    db: sqlite3.Connection, turn_id: str, iteration: int, cutoff: int, clipped: bool
) -> dict:
    """按从零开始的迭代序号读取当时的模型输入、声明、尝试和调用结果。"""
    if type(iteration) is not int or not 0 <= iteration < 2**63:
        raise CoreError("INVALID_ARGUMENT", "迭代序号无效")
    row = db.execute(
        """SELECT i.*,s.configuration_node_id,s.policy FROM model_iterations i
        LEFT JOIN turn_tool_snapshots s USING(turn_id,iteration) WHERE turn_id=? AND iteration=?""",
        (turn_id, iteration),
    ).fetchone()
    if row is None or not (attempts := _attempts(db, row["request_id"], cutoff)):
        raise CoreError("ITERATION_NOT_FOUND", "可见范围内没有该迭代")
    try:
        checkpoint = ExecutionCheckpoint.decode(row["checkpoint"])
        policy = TurnToolPolicy.model_validate_json(row["policy"])
        if checkpoint.iterations != iteration:
            raise ValueError
    except (ValueError, CoreError) as exc:
        raise CoreError("HISTORY_UNAVAILABLE", "原迭代的输入或工具快照缺失或无效") from exc
    selected = next((a["call_id"] for a in attempts if a["node_id"]), None)
    if clipped:
        for attempt in attempts:
            if not attempt["node_id"]:
                attempt["receipt"] = None
    return {
        "iteration": iteration,
        "request_id": row["request_id"],
        "base_node_id": row["base_node_id"],
        "state_node_id": row["state_node_id"],
        "configuration_node_id": row["configuration_node_id"],
        "delivery_cutoff": row["delivery_cutoff"],
        "configuration_cutoff": row["configuration_cutoff"],
        "delivery_ids": json.loads(row["delivery_ids"]),
        "inputs": [input_wire(item) for item in checkpoint.inputs],
        "replacements": [list(item) for item in checkpoint.replacements],
        "managed": bool(row["managed"]),
        "policy": policy.model_dump(mode="json"),
        "attempts": attempts,
        "adopted_call_id": selected,
        "tools": calls_at(db, turn_id, cutoff, step=iteration + 1, clipped=clipped),
    }
