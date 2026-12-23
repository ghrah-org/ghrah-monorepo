# ruff: noqa: E501
"""人工评审、重新质检与显式发布请求的同步命令实现（事务内 CAS 与幂等）。"""

from __future__ import annotations

import sqlite3
from typing import Any

from .contracts import publish_request, reassess_request, review_request
from .domain.models import EvolutionError, sha256_digest, utc_timestamp
from .domain.policies import get_policy
from .store.gate_ops import (
    evaluate_candidate_state,
    publication_rows,
)
from .store.operations import (
    get_conn_candidate,
    get_conn_run,
    insert_assessment,
    loads,
    new_submit_key,
)
from .store.views import build_candidate_view

_APPROVED = "approved"
_REJECTED = "rejected"
_FRESHNESS = frozenset(("QUALITY_REPORT_EXPIRED", "REPORT_TIME_INVALID"))


def _ineligible(evaluation: dict[str, Any]) -> EvolutionError:
    reasons = list(evaluation["reasons"])
    text = ", ".join(reasons) or "UNKNOWN"
    if reasons and set(reasons) <= _FRESHNESS:
        return EvolutionError(
            "REPORT_EXPIRED",
            f"质检报告已过期或时间无效: {text}",
            details={"reasons": reasons},
        )
    return EvolutionError("NOT_ELIGIBLE", f"门禁未通过: {text}", details={"reasons": reasons})


def _human_passed(evaluation: dict[str, Any]) -> bool:
    return any(
        item.get("code") == "human_approval" and item.get("status") == "pass"
        for item in evaluation["checks"]
    )


def _require_owned_key(conn: sqlite3.Connection, sql: str, key: str, digest: str) -> None:
    row = conn.execute(sql, (key,)).fetchone()
    if row is not None and row[0] != digest:
        raise EvolutionError("IDEMPOTENCY_CONFLICT", "同一幂等键不能用于不同请求")


def _assessments(conn: sqlite3.Connection, candidate_id: str) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT * FROM assessments WHERE candidate_id=? ORDER BY seq", (candidate_id,)
    ).fetchall()
    return [dict(row) for row in rows]


class ReviewActionsMixin:
    """供 EvolutionService 混入的评审/发布/重评动作；依赖宿主提供 store、ids、clock、_now。"""

    store: Any
    ids: Any
    clock: Any

    def _now(self) -> Any:  # pragma: no cover - 由宿主实现覆盖
        raise NotImplementedError

    def _action_candidate_approve(self, payload: object, principal: str) -> dict[str, Any]:
        """人工批准当前门禁；要求候选版本与门禁摘要匹配。"""
        request = review_request(payload)
        return self._review(request, principal, _APPROVED)

    def _action_candidate_reject(self, payload: object, principal: str) -> dict[str, Any]:
        """人工拒绝当前门禁；不要求门禁 eligible，但版本必须匹配。"""
        request = review_request(payload)
        return self._review(request, principal, _REJECTED)

    def _review(self, request: dict[str, Any], principal: str, decision: str) -> dict[str, Any]:
        candidate_id = request["candidate_id"]
        key = request["idempotency_key"]
        digest = sha256_digest(
            {
                "action": decision,
                "candidate_id": candidate_id,
                "expected_revision": request["expected_revision"],
                "expected_gate_digest": request["expected_gate_digest"],
                "note": request["note"],
                "reviewer": principal,
            }
        )
        scope = f"candidate_review:{candidate_id}"
        with self.store.transaction() as conn:
            previous = self.store._command_result(conn, scope, key, digest)
            if previous is not None:
                return previous
            row = get_conn_candidate(conn, candidate_id)
            run = get_conn_run(conn, row["run_id"])
            if row["revision"] != request["expected_revision"]:
                raise EvolutionError(
                    "REVISION_CONFLICT",
                    "候选版本已变化，请刷新后重试",
                    details={"revision": row["revision"]},
                )
            publications = publication_rows(conn, candidate_id)
            if decision == _REJECTED and any(p["status"] == "published" for p in publications):
                raise EvolutionError("ALREADY_PUBLISHED", "候选已发布，不能撤回为拒绝")
            if decision == _APPROVED and row["stage_state"] != "staged":
                raise EvolutionError("CANDIDATE_INVALID", "候选未成功暂存，不能批准")
            if decision == _APPROVED and (run["cancel_requested"] or run["status"] == "cancelled"):
                raise EvolutionError("RUN_CANCELLED", "运行已取消，不能批准候选")
            state = evaluate_candidate_state(conn, self.store, row, run, now=self._now())
            gate_row = state["gate_row"]
            evaluation = state["evaluation"]
            if decision == _APPROVED:
                if gate_row is None:
                    raise EvolutionError("GATE_CHANGED", "当前门禁尚未生成，请刷新后重试")
                if gate_row["digest"] != request["expected_gate_digest"]:
                    raise EvolutionError(
                        "GATE_CHANGED",
                        "门禁摘要已变化，请刷新后重试",
                        details={"gate_digest": gate_row["digest"]},
                    )
                if gate_row["digest"] != evaluation["evaluation_digest"]:
                    raise EvolutionError("GATE_CHANGED", "门禁事实已变化，请刷新后重试")
                if not evaluation["eligible"]:
                    raise _ineligible(evaluation)
            elif gate_row is None:
                raise EvolutionError("GATE_CHANGED", "当前没有可评审的门禁，请刷新后重试")
            if state["review_row"] is not None:
                raise EvolutionError("REVIEW_EXISTS", "当前门禁已经有人工评审决定")
            _require_owned_key(
                conn,
                "SELECT request_digest FROM reviews WHERE idempotency_key=?",
                key,
                digest,
            )
            review_id = self.ids.new_id()
            now_text = utc_timestamp(state["now"])
            conn.execute(
                "INSERT INTO reviews(id,candidate_id,gate_id,decision,reviewer_principal,note,idempotency_key,request_digest,created_at) VALUES (?,?,?,?,?,?,?,?,?)",
                (
                    review_id,
                    candidate_id,
                    gate_row["id"],
                    decision,
                    principal,
                    request["note"],
                    key,
                    digest,
                    now_text,
                ),
            )
            conn.execute(
                "UPDATE candidates SET revision=revision+1,updated_at=? WHERE id=? AND revision=?",
                (now_text, candidate_id, request["expected_revision"]),
            )
            self.store._event(
                conn,
                row["run_id"],
                "candidate_reviewed",
                {
                    "candidate_id": candidate_id,
                    "review_id": review_id,
                    "decision": decision,
                    "gate_id": gate_row["id"],
                },
                now_text,
            )
            candidate_view = build_candidate_view(
                self.store, candidate_id, connection=conn, now=state["now"]
            )
            response = {
                "review_id": review_id,
                "candidate_id": candidate_id,
                "decision": decision,
                "revision": candidate_view["revision"],
                "candidate": candidate_view,
            }
            self.store._remember(conn, scope, key, digest, response, now_text)
            return response

    def _action_candidate_publish(self, payload: object, principal: str) -> dict[str, Any]:
        """仅人工批准后允许创建发布请求；只入队，不在此处调用 Core。"""
        del principal
        request = publish_request(payload)
        candidate_id = request["candidate_id"]
        key = request["idempotency_key"]
        digest = sha256_digest({"action": "publish", **request})
        scope = f"candidate_publish:{candidate_id}"
        with self.store.transaction() as conn:
            previous = self.store._command_result(conn, scope, key, digest)
            if previous is not None:
                return previous
            row = get_conn_candidate(conn, candidate_id)
            run = get_conn_run(conn, row["run_id"])
            if row["revision"] != request["expected_revision"]:
                raise EvolutionError(
                    "REVISION_CONFLICT",
                    "候选版本已变化，请刷新后重试",
                    details={"revision": row["revision"]},
                )
            publications = publication_rows(conn, candidate_id)
            for item in reversed(publications):
                if item["status"] == "published":
                    raise EvolutionError("ALREADY_PUBLISHED", "候选已发布")
                if item["status"] in ("queued", "sending"):
                    raise EvolutionError("PUBLICATION_EXISTS", "已有等待发送的发布请求")
            if publications and publications[-1]["status"] == "failed":
                prior_error = loads(publications[-1].get("error_json")) or {}
                if not prior_error.get("retryable", False):
                    raise EvolutionError(
                        "PUBLICATION_FAILED",
                        "上一次发布已被拒绝，不能换键绕过同一 promote_key",
                    )
            if run["cancel_requested"] or run["status"] == "cancelled":
                raise EvolutionError("RUN_CANCELLED", "运行已取消，不能发布")
            if row["stage_state"] != "staged":
                raise EvolutionError("NOT_ELIGIBLE", "候选未处于已暂存状态")
            state = evaluate_candidate_state(conn, self.store, row, run, now=self._now())
            gate_row = state["gate_row"]
            evaluation = state["evaluation"]
            if (
                gate_row is None
                or gate_row["digest"] != request["gate_digest"]
                or gate_row["digest"] != evaluation["evaluation_digest"]
            ):
                raise EvolutionError("GATE_CHANGED", "门禁摘要已变化，请重新批准")
            if not evaluation["eligible"]:
                raise _ineligible(evaluation)
            review_row = state["review_row"]
            if review_row is None or review_row["decision"] != _APPROVED:
                raise EvolutionError("REVIEW_REQUIRED", "发布前必须由人工批准当前门禁")
            if review_row["id"] != request["review_id"]:
                raise EvolutionError("REVIEW_MISMATCH", "review_id 与当前门禁的批准不匹配")
            if not _human_passed(evaluation):
                raise EvolutionError("APPROVAL_STALE", "批准已失效，请重新评审")
            _require_owned_key(
                conn,
                "SELECT request_digest FROM publication_requests WHERE idempotency_key=?",
                key,
                digest,
            )
            now_text = utc_timestamp(state["now"])
            publication_id = self.ids.new_id()
            promote_key = "evolution:" + row["core_candidate_id"]
            try:
                conn.execute(
                    "INSERT INTO publication_requests(id,candidate_id,gate_id,review_id,idempotency_key,request_digest,promote_key,status,created_at,updated_at) VALUES (?,?,?,?,?,?,?,'queued',?,?)",
                    (
                        publication_id,
                        candidate_id,
                        gate_row["id"],
                        review_row["id"],
                        key,
                        digest,
                        promote_key,
                        now_text,
                        now_text,
                    ),
                )
            except sqlite3.IntegrityError as exc:
                raise EvolutionError("PUBLICATION_EXISTS", "已有进行中的发布请求") from exc
            conn.execute(
                "UPDATE candidates SET revision=revision+1,updated_at=? WHERE id=?",
                (now_text, candidate_id),
            )
            self.store._event(
                conn,
                row["run_id"],
                "publication_requested",
                {
                    "publication_request_id": publication_id,
                    "candidate_id": candidate_id,
                    "gate_digest": gate_row["digest"],
                    "review_id": review_row["id"],
                },
                now_text,
            )
            response = {
                "publication_request_id": publication_id,
                "candidate_id": candidate_id,
                "status": "queued",
                "revision": request["expected_revision"] + 1,
            }
            self.store._remember(conn, scope, key, digest, response, now_text)
            return response

    def _action_candidate_reassess(self, payload: object, principal: str) -> dict[str, Any]:
        """在报告过期或失败后追加新评估；保留旧评估和门禁供审计。"""
        del principal
        request = reassess_request(payload)
        candidate_id = request["candidate_id"]
        key = request["idempotency_key"]
        digest = sha256_digest(
            {
                "action": "reassess",
                "candidate_id": candidate_id,
                "expected_revision": request["expected_revision"],
            }
        )
        scope = f"candidate_reassess:{candidate_id}"
        with self.store.transaction() as conn:
            previous = self.store._command_result(conn, scope, key, digest)
            if previous is not None:
                return previous
            row = get_conn_candidate(conn, candidate_id)
            run = get_conn_run(conn, row["run_id"])
            if row["revision"] != request["expected_revision"]:
                raise EvolutionError(
                    "REVISION_CONFLICT",
                    "候选版本已变化，请刷新后重试",
                    details={"revision": row["revision"]},
                )
            if row["stage_state"] != "staged":
                raise EvolutionError("CANDIDATE_INVALID", "只有已暂存候选可以重新发起质检")
            if run["cancel_requested"] or run["status"] == "cancelled":
                raise EvolutionError("RUN_CANCELLED", "运行已取消，不能重新发起质检")
            publications = publication_rows(conn, candidate_id)
            for item in reversed(publications):
                if item["status"] == "published":
                    raise EvolutionError("ALREADY_PUBLISHED", "候选已发布")
                if item["status"] in ("queued", "sending"):
                    raise EvolutionError("PUBLICATION_EXISTS", "发布请求进行中，不能重新质检")
            state = evaluate_candidate_state(conn, self.store, row, run, now=self._now())
            assessment = state["assessment"]
            need = assessment is None
            if assessment is not None:
                status = assessment["status"]
                if status in ("failed", "rejected", "inconclusive"):
                    need = True
                elif status == "passed":
                    report = assessment.get("report")
                    reasons = set(state["evaluation"]["reasons"])
                    if not isinstance(report, dict) or reasons & _FRESHNESS:
                        need = True
            if not need:
                raise EvolutionError("NOTHING_TO_REASSESS", "当前评估仍在进行或报告新鲜有效")
            policy = get_policy(run["policy_id"])
            assert policy is not None
            next_seq = (
                max((item["seq"] for item in _assessments(conn, candidate_id)), default=0) + 1
            )
            assessment_id = self.ids.new_id()
            now = self._now()
            now_text = utc_timestamp(now)
            insert_assessment(
                self.store,
                assessment_id=assessment_id,
                candidate_id=candidate_id,
                seq=next_seq,
                submit_key=new_submit_key(candidate_id, assessment_id),
                connection=conn,
            )
            conn.execute(
                "UPDATE candidates SET revision=revision+1,updated_at=? WHERE id=?",
                (now_text, candidate_id),
            )
            self.store._event(
                conn,
                row["run_id"],
                "reassess_requested",
                {"candidate_id": candidate_id, "assessment_id": assessment_id},
                now_text,
            )
            view = build_candidate_view(self.store, candidate_id, connection=conn, now=now)
            self.store._remember(conn, scope, key, digest, view, now_text)
            return view
