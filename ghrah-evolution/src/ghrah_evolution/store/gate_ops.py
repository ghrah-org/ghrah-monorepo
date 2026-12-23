# ruff: noqa: E501
"""门禁与评估的读取、即时重算与追加写入；不缓存过期的 eligible。"""

from __future__ import annotations

import sqlite3
from datetime import datetime
from typing import Any

from ..domain.gate import evaluate_gate
from .operations import dumps, loads, now_text
from .store import EvolutionStore

_CANDIDATE_WORK_STATES = ("draft", "staging")


def assessment_dict(row: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
    """把评估行转换为带已解码 report 的字典。"""
    data = dict(row)
    data["report"] = loads(data.pop("report_json", None))
    return data


def latest_assessment(conn: sqlite3.Connection, candidate_id: str) -> dict[str, Any] | None:
    """读取候选最新评估（含解码后的报告）。"""
    row = conn.execute(
        "SELECT * FROM assessments WHERE candidate_id=? ORDER BY seq DESC LIMIT 1",
        (candidate_id,),
    ).fetchone()
    return None if row is None else assessment_dict(row)


def list_assessments(conn: sqlite3.Connection, candidate_id: str) -> list[dict[str, Any]]:
    """按 seq 升序读取候选全部评估。"""
    rows = conn.execute(
        "SELECT * FROM assessments WHERE candidate_id=? ORDER BY seq", (candidate_id,)
    ).fetchall()
    return [assessment_dict(row) for row in rows]


def latest_gate(conn: sqlite3.Connection, candidate_id: str) -> dict[str, Any] | None:
    """读取候选序号最大的门禁行。"""
    row = conn.execute(
        "SELECT * FROM gates WHERE candidate_id=? ORDER BY seq DESC LIMIT 1", (candidate_id,)
    ).fetchone()
    return None if row is None else dict(row)


def gate_for_assessment(
    conn: sqlite3.Connection, candidate_id: str, assessment_id: str
) -> dict[str, Any] | None:
    """读取绑定到指定评估的门禁行。"""
    row = conn.execute(
        "SELECT * FROM gates WHERE candidate_id=? AND assessment_id=? ORDER BY seq DESC LIMIT 1",
        (candidate_id, assessment_id),
    ).fetchone()
    return None if row is None else dict(row)


def review_for_gate(conn: sqlite3.Connection, gate_id: str) -> dict[str, Any] | None:
    """读取门禁上的人工评审决定。"""
    row = conn.execute("SELECT * FROM reviews WHERE gate_id=?", (gate_id,)).fetchone()
    return None if row is None else dict(row)


def publication_rows(conn: sqlite3.Connection, candidate_id: str) -> list[dict[str, Any]]:
    """按创建顺序读取候选的发布请求。"""
    rows = conn.execute(
        "SELECT * FROM publication_requests WHERE candidate_id=? ORDER BY created_at,rowid",
        (candidate_id,),
    ).fetchall()
    return [dict(row) for row in rows]


def _review_argument(
    gate_row: dict[str, Any] | None,
    review_row: dict[str, Any] | None,
    assessment: dict[str, Any] | None,
) -> dict[str, Any] | None:
    if gate_row is None or review_row is None:
        return None
    return {
        "decision": review_row["decision"],
        "gate_digest": gate_row["digest"],
        "report_digest": assessment.get("report_digest") if assessment else None,
        "assessment_id": gate_row["assessment_id"],
    }


def compute_gate(
    *,
    candidate: dict[str, Any],
    run: dict[str, Any],
    assessment: dict[str, Any] | None,
    gate_row: dict[str, Any] | None,
    review_row: dict[str, Any] | None,
    now: datetime,
    evaluation_id: str,
) -> dict[str, Any]:
    """按当前持久事实即时重算门禁，不信任旧 eligible 缓存。"""
    stage_state = candidate["stage_state"]
    valid_patch = (
        stage_state in _CANDIDATE_WORK_STATES + ("staged", "stage_failed")
        and candidate.get("invalid_reason") is None
    )
    changed = [candidate["target_member"]] if valid_patch else None
    core_stage = None
    if stage_state == "staged" and candidate.get("core_candidate_id"):
        core_stage = {
            "status": "staged",
            "candidate_id": candidate["core_candidate_id"],
            "digest": candidate["core_candidate_digest"],
            "baseline_version_id": candidate["baseline_version_id"],
            "baseline_digest": candidate["baseline_digest"],
            "changed_paths": loads(candidate.get("core_changed_paths_json")) or [],
        }
    candidate_arg = {
        "id": candidate["id"],
        "target_member": candidate["target_member"],
        "changed_paths": changed,
        "patch_valid": valid_patch,
        "patch_error": candidate.get("invalid_reason"),
        "core_candidate_id": candidate.get("core_candidate_id"),
        "core_candidate_digest": candidate.get("core_candidate_digest"),
        "baseline_version_id": candidate["baseline_version_id"],
        "baseline_digest": candidate["baseline_digest"],
    }
    cancelled = bool(run["cancel_requested"]) or run["status"] == "cancelled"
    return evaluate_gate(
        candidate=candidate_arg,
        core_stage=core_stage,
        latest_assessment=assessment,
        review=_review_argument(gate_row, review_row, assessment),
        now=now,
        evaluation_id=evaluation_id,
        run_cancelled=cancelled,
    )


def evaluate_candidate_state(
    conn: sqlite3.Connection,
    store: EvolutionStore,
    candidate: dict[str, Any],
    run: dict[str, Any],
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    """读取候选最新评估/门禁/评审并即时重算门禁事实。"""
    assessment = latest_assessment(conn, candidate["id"])
    gate_row = latest_gate(conn, candidate["id"])
    if gate_row is not None and (
        assessment is None or gate_row.get("assessment_id") != assessment["id"]
    ):
        gate_row = None
    review_row = review_for_gate(conn, gate_row["id"]) if gate_row is not None else None
    current_time = now or store.clock()
    evaluation = compute_gate(
        candidate=candidate,
        run=run,
        assessment=assessment,
        gate_row=gate_row,
        review_row=review_row,
        now=current_time,
        evaluation_id=gate_row["id"] if gate_row is not None else "pending",
    )
    return {
        "assessment": assessment,
        "gate_row": gate_row,
        "review_row": review_row,
        "evaluation": evaluation,
        "now": current_time,
    }


def insert_gate(
    store: EvolutionStore,
    *,
    gate_id: str,
    candidate_id: str,
    assessment_id: str | None,
    evaluation: dict[str, Any],
) -> str:
    """追加一部门禁记录并返回其摘要。"""
    now = now_text(store)
    digest = evaluation["evaluation_digest"]
    with store.transaction() as conn:
        next_seq = conn.execute(
            "SELECT COALESCE(MAX(seq),0)+1 FROM gates WHERE candidate_id=?", (candidate_id,)
        ).fetchone()[0]
        conn.execute(
            "INSERT INTO gates(id,candidate_id,assessment_id,seq,digest,eligible,evaluation_json,created_at) VALUES (?,?,?,?,?,?,?,?)",
            (
                gate_id,
                candidate_id,
                assessment_id,
                next_seq,
                digest,
                1 if evaluation["eligible"] else 0,
                dumps(evaluation),
                now,
            ),
        )
        run_id = conn.execute(
            "SELECT run_id FROM candidates WHERE id=?", (candidate_id,)
        ).fetchone()[0]
        store._event(
            conn,
            run_id,
            "gate_evaluated",
            {"candidate_id": candidate_id, "gate_id": gate_id, "eligible": evaluation["eligible"]},
            now,
        )
    return digest
