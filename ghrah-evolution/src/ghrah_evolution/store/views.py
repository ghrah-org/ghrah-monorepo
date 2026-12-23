"""自进化运行时线格式的只读投影：即时重算门禁、派生阶段与评审视图。"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta
from typing import Any

from ..domain.models import EvolutionError, parse_timestamp
from .gate_ops import (
    evaluate_candidate_state,
    list_assessments,
    publication_rows,
)
from .operations import (
    evidence_items_for,
    loads,
    run_row,
    snapshot_for,
    unit_rows,
)
from .store import EvolutionStore

_TERMINAL_STAGES = ("submitting", "pending")
_TOLERANCE = timedelta(seconds=30)


def _fresh(assessment: dict[str, Any] | None, now: datetime) -> bool:
    if not isinstance(assessment, dict) or assessment.get("status") == "failed":
        return False
    report = assessment.get("report")
    if not isinstance(report, dict):
        return False
    try:
        created = parse_timestamp(report["created_at"])
        expires = parse_timestamp(report["expires_at"])
    except KeyError, TypeError, ValueError:
        return False
    return created <= now + _TOLERANCE and now < expires


def _verdict(assessment: dict[str, Any] | None) -> str | None:
    if not isinstance(assessment, dict):
        return None
    report = assessment.get("report")
    return report.get("verdict") if isinstance(report, dict) else None


def _gate_wire(evaluation: dict[str, Any], gate_id: str | None) -> dict[str, Any]:
    return {
        "evaluation_id": gate_id if gate_id is not None else evaluation.get("evaluation_id"),
        "digest": evaluation["evaluation_digest"],
        "eligible": bool(evaluation["eligible"]),
        "reasons": list(evaluation["reasons"]),
        "checks": list(evaluation["checks"]),
        "behavior": evaluation["behavior"],
        "human_approval_required": evaluation["human_approval_required"],
        "automatic_publication_allowed": evaluation["automatic_publication_allowed"],
        "evaluated_at": evaluation["evaluated_at"],
    }


def ui_stage(
    candidate: dict[str, Any],
    state: dict[str, Any],
    publication: dict[str, Any] | None,
) -> str:
    """按候选派生事实计算 UI 阶段，不持久化第二套状态。"""
    stage_state = candidate["stage_state"]
    if "RUN_CANCELLED" in state["evaluation"]["reasons"]:
        return "blocked"
    if stage_state in ("invalid", "stage_failed"):
        return "blocked"
    if stage_state in ("draft", "staging"):
        return "staging"
    status = (publication or {}).get("status")
    if status == "published":
        return "published"
    if status in ("queued", "sending"):
        return "publishing"
    assessment = state["assessment"]
    if assessment is None or assessment["status"] in _TERMINAL_STAGES:
        return "assessing"
    if assessment["status"] == "failed":
        return "blocked"
    review = state["review_row"]
    if review is not None:
        if review["decision"] == "rejected":
            return "review_rejected"
        return "approved" if state["evaluation"]["eligible"] else "blocked"
    return "awaiting_review" if state["evaluation"]["eligible"] else "blocked"


def _assessment_wire(assessment: dict[str, Any], now: datetime) -> dict[str, Any]:
    report = assessment.get("report")
    return {
        "id": assessment["id"],
        "status": assessment["status"],
        "error_code": assessment.get("error_code"),
        "error_message": assessment.get("error_message"),
        "inspection_id": assessment.get("inspection_id"),
        "report_id": assessment.get("report_id"),
        "report_digest": assessment.get("report_digest"),
        "verdict": _verdict(assessment),
        "policy_id": assessment.get("policy_id"),
        "report_created_at": assessment.get("report_created_at"),
        "expires_at": assessment.get("expires_at"),
        "fresh": _fresh(assessment, now),
        "report": report,
    }


def _review_wire(review: dict[str, Any] | None) -> dict[str, Any] | None:
    if review is None:
        return None
    return {
        "decision": review["decision"],
        "id": review["id"],
        "reviewer": review["reviewer_principal"],
        "note": review["note"],
        "gate_digest": None,
        "created_at": review["created_at"],
    }


def _publication_wire(rows: list[dict[str, Any]]) -> dict[str, Any]:
    if not rows:
        return {"request_id": None, "status": "not_requested", "version": None, "error": None}
    row = rows[-1]
    version = None
    if row["status"] == "published":
        version = {"version_id": row.get("version_id"), "version_label": row.get("version_label")}
    return {
        "request_id": row["id"],
        "status": row["status"],
        "version": version,
        "error": loads(row.get("error_json")),
    }


def _diagnosis_evidence(
    store: EvolutionStore, run_id: str, seqs: list[int]
) -> list[dict[str, Any]]:
    if not seqs:
        return []
    wanted = set(seqs)
    items: list[dict[str, Any]] = []
    for item in evidence_items_for(store, run_id):
        if item.get("seq") not in wanted:
            continue
        text = item.get("text")
        if not isinstance(text, str):
            for key in ("output", "content", "error", "result"):
                if isinstance(item.get(key), str):
                    text = item[key]
                    break
        role = item.get("role")
        items.append(
            {
                "seq": item.get("seq"),
                "kind": item.get("kind"),
                "role": role if isinstance(role, str) else None,
                "text": (text if isinstance(text, str) else "")[:1200],
            }
        )
    return items


def build_candidate_view(
    store: EvolutionStore,
    candidate_id: str,
    *,
    connection: sqlite3.Connection | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """组装 candidate_get 的完整线格式；可在服务事务的连接上调用。"""
    if connection is None:
        with store._connect() as conn:
            return build_candidate_view(store, candidate_id, connection=conn, now=now)
    conn = connection
    if True:
        row = conn.execute("SELECT * FROM candidates WHERE id=?", (candidate_id,)).fetchone()
        if row is None:
            raise EvolutionError("CANDIDATE_NOT_FOUND", "候选不存在")
        candidate = dict(row)
        run_row_data = conn.execute(
            "SELECT * FROM runs WHERE id=?", (candidate["run_id"],)
        ).fetchone()
        if run_row_data is None:
            raise EvolutionError("RUN_NOT_FOUND", "运行不存在")
        run = dict(run_row_data)
        state = evaluate_candidate_state(conn, store, candidate, run, now=now)
        current_time: datetime = state["now"]
        evaluation = state["evaluation"]
        gate_row = state["gate_row"]
        assessment = state["assessment"]
        publications = publication_rows(conn, candidate_id)
        review = _review_wire(state["review_row"])
        if review is not None and gate_row is not None:
            review["gate_digest"] = gate_row["digest"]
        history = [
            {
                "id": item["id"],
                "status": item["status"],
                "verdict": _verdict(item),
                "error_code": item.get("error_code"),
                "error_message": item.get("error_message"),
                "created_at": item["created_at"],
                "finished_at": item.get("finished_at"),
            }
            for item in list_assessments(conn, candidate_id)
        ]
        stage_error = loads(candidate.get("stage_error_json"))
        return {
            "candidate_id": candidate["id"],
            "run_id": candidate["run_id"],
            "ordinal": candidate["ordinal"],
            "revision": candidate["revision"],
            "generator": candidate["generator"],
            "target_member": candidate["target_member"],
            "baseline": {
                "ability_version_id": candidate["baseline_version_id"],
                "digest": candidate["baseline_digest"],
            },
            "diagnosis": candidate["diagnosis"],
            "evidence_seqs": loads(candidate.get("evidence_seqs_json")) or [],
            "diagnosis_evidence": _diagnosis_evidence(
                store, candidate["run_id"], loads(candidate.get("evidence_seqs_json")) or []
            ),
            "draft": loads(candidate["draft_json"]),
            "diff": loads(candidate.get("diff_json")),
            "patched_sha256": candidate.get("patched_sha256"),
            "stage": {
                "state": ui_stage(candidate, state, publications[-1] if publications else None),
                "execution_state": candidate["stage_state"],
                "invalid_reason": candidate.get("invalid_reason"),
                "core_candidate_id": candidate.get("core_candidate_id"),
                "core_candidate_digest": candidate.get("core_candidate_digest"),
                "changed_paths": loads(candidate.get("core_changed_paths_json")) or [],
                "error_code": stage_error.get("code") if isinstance(stage_error, dict) else None,
                "error": stage_error,
            },
            "assessment": _assessment_wire(assessment, current_time)
            if assessment is not None
            else None,
            "gate": _gate_wire(evaluation, gate_row["id"]) if gate_row is not None else None,
            "review": review,
            "publication": _publication_wire(publications),
            "assessments_history": history,
            "created_at": candidate["created_at"],
            "updated_at": candidate["updated_at"],
        }


def candidate_summary(
    conn: sqlite3.Connection, store: EvolutionStore, candidate: dict[str, Any], run: dict[str, Any]
) -> dict[str, Any]:
    """组装 run_get/run_list 中候选摘要项。"""
    state = evaluate_candidate_state(conn, store, candidate, run)
    publications = publication_rows(conn, candidate["id"])
    publication = _publication_wire(publications)
    review_row = state["review_row"]
    review = "pending"
    if review_row is not None:
        review = "approved" if review_row["decision"] == "approved" else "rejected"
    return {
        "candidate_id": candidate["id"],
        "ordinal": candidate["ordinal"],
        "generator": candidate["generator"],
        "stage": ui_stage(candidate, state, publications[-1] if publications else None),
        "headline": candidate["diagnosis"][:120],
        "eligible": bool(state["evaluation"]["eligible"]),
        "review": review,
        "publication": publication["status"],
        "revision": candidate["revision"],
    }


def build_run_view(store: EvolutionStore, run_id: str) -> dict[str, Any]:
    """组装 run_submit/get/cancel 的统一运行视图。"""
    run = run_row(store, run_id)
    snapshot = snapshot_for(store, run_id)
    units = unit_rows(store, run_id)
    generation = loads(run.get("generation_json")) or {}
    error = loads(run.get("error_json"))
    with store._connect() as conn:
        candidates = [
            dict(row)
            for row in conn.execute(
                "SELECT * FROM candidates WHERE run_id=? ORDER BY ordinal", (run_id,)
            ).fetchall()
        ]
        summaries = [candidate_summary(conn, store, candidate, run) for candidate in candidates]
    warning_codes = generation.get("error_codes") if isinstance(generation, dict) else None
    error_codes: list[str] = [str(code) for code in warning_codes] if warning_codes else []
    if run["status"] == "completed" and not candidates and "NO_CANDIDATES" not in error_codes:
        error_codes.append("NO_CANDIDATES")
    if isinstance(error, dict) and error.get("code") and error["code"] not in error_codes:
        error_codes.append(str(error["code"]))
    evidence_status = "pending"
    evidence: dict[str, Any] = {
        "status": evidence_status,
        "digest": None,
        "item_count": 0,
        "redactions": {},
        "omitted_count": 0,
        "modeled_seqs": [],
    }
    if snapshot is not None:
        evidence.update(
            {
                "status": snapshot["status"],
                "digest": snapshot["digest"],
                "item_count": snapshot["item_count"],
                "redactions": loads(snapshot["redactions_json"]) or {},
                "omitted_count": snapshot["omitted_count"],
            }
        )
    modeled = generation.get("modeled_seqs") if isinstance(generation, dict) else None
    if isinstance(modeled, list) and all(
        isinstance(seq, int) and not isinstance(seq, bool) for seq in modeled
    ):
        evidence["modeled_seqs"] = modeled
    unit_items = []
    for unit in units:
        stored = loads(unit["payload_json"])
        payload = stored.get("payload") if isinstance(stored, dict) else None
        unit_items.append(
            {
                "id": unit["id"],
                "ordinal": unit["ordinal"],
                "kind": unit["kind"],
                "target": bool(stored.get("target")) if isinstance(stored, dict) else False,
                "target_member": unit["target_member"],
                "evidence_seqs": stored.get("evidence_seqs", [])
                if isinstance(stored, dict)
                else [],
                "payload": payload if isinstance(payload, dict) else {},
            }
        )
    return {
        "run_id": run["id"],
        "revision": run["revision"],
        "status": run["status"],
        "stage": run["stage"],
        "cancel_requested": bool(run["cancel_requested"]),
        "error": error,
        "source": loads(run["source_json"]),
        "target": loads(run["target_json"]),
        "policy": {
            "id": run["policy_id"],
            "version": run["policy_version"],
            "policy_digest": run["policy_digest"],
        },
        "generation": {
            "requested": generation.get("requested", run["policy_id"]),
            "used": generation.get("used"),
            "degraded_reason": generation.get("degraded_reason"),
            "model_call_id": generation.get("model_call_id"),
        },
        "evidence": evidence,
        "units": unit_items,
        "candidates": summaries,
        "error_codes": error_codes,
        "created_at": run["created_at"],
        "updated_at": run["updated_at"],
        "started_at": run.get("started_at"),
        "finished_at": run.get("finished_at"),
    }
