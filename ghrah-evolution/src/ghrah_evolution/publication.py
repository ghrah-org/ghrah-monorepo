# ruff: noqa: E501
"""显式发布请求的 Worker 驱动：认领前复核门禁，按稳定 promote_key 调 Core。"""

from __future__ import annotations

from typing import Any

from .domain.models import utc_timestamp
from .ports import CandidatePublisher, Clock, PortUnavailable, PromotionResult, SystemClock
from .store.gate_ops import evaluate_candidate_state
from .store.operations import (
    dumps,
    get_conn_candidate,
    get_conn_run,
)
from .store.store import EvolutionStore


def _human_passed(evaluation: dict[str, Any]) -> bool:
    return any(
        item.get("code") == "human_approval" and item.get("status") == "pass"
        for item in evaluation["checks"]
    )


class PublicationDriver:
    """依次推进 sending 轮询与 queued 发布请求，不在事务中等待网络。"""

    def __init__(
        self,
        store: EvolutionStore,
        publisher: CandidatePublisher,
        clock: Clock | None = None,
    ):
        self.store = store
        self.publisher = publisher
        self.clock: Clock = clock or SystemClock()

    def _now_text(self) -> str:
        return utc_timestamp(self.clock.now())

    def _mark_failed(
        self,
        conn: Any,
        row: dict[str, Any],
        code: str,
        message: str,
        retryable: bool,
        now: str,
        *,
        promotion_id: str | None = None,
        only_sending: bool = False,
    ) -> None:
        current = conn.execute(
            "SELECT * FROM publication_requests WHERE id=?", (row["id"],)
        ).fetchone()
        if current is None:
            return
        if only_sending and current["status"] != "sending":
            return
        if current["status"] in ("published", "failed"):
            return
        error = {"code": code, "message": message, "retryable": bool(retryable)}
        conn.execute(
            "UPDATE publication_requests SET status='failed',promote_id=COALESCE(?,promote_id),error_json=?,updated_at=?,finished_at=? WHERE id=?",
            (promotion_id, dumps(error), now, now, row["id"]),
        )
        conn.execute(
            "UPDATE candidates SET revision=revision+1,updated_at=? WHERE id=?",
            (now, row["candidate_id"]),
        )
        run_id = conn.execute(
            "SELECT run_id FROM candidates WHERE id=?", (row["candidate_id"],)
        ).fetchone()[0]
        self.store._event(
            conn,
            run_id,
            "publication_failed",
            {"publication_request_id": row["id"], "error": error},
            now,
        )

    def _claim_next(self) -> dict[str, Any] | None:
        while True:
            with self.store.transaction() as conn:
                raw = conn.execute(
                    "SELECT * FROM publication_requests WHERE status='queued' ORDER BY created_at,rowid LIMIT 1"
                ).fetchone()
                if raw is None:
                    return None
                row = dict(raw)
                now = utc_timestamp(self.clock.now())
                candidate = get_conn_candidate(conn, row["candidate_id"])
                run = get_conn_run(conn, candidate["run_id"])
                failure: tuple[str, str] | None = None
                if run["cancel_requested"] or run["status"] == "cancelled":
                    failure = ("RUN_CANCELLED", "运行已取消，发布请求未发送")
                elif candidate["stage_state"] != "staged":
                    failure = ("NOT_ELIGIBLE", "候选不再处于已暂存状态")
                else:
                    state = evaluate_candidate_state(
                        conn, self.store, candidate, run, now=self.clock.now()
                    )
                    evaluation = state["evaluation"]
                    gate_row = state["gate_row"]
                    review_row = state["review_row"]
                    if (
                        gate_row is None
                        or gate_row["id"] != row["gate_id"]
                        or gate_row["digest"] != evaluation["evaluation_digest"]
                    ):
                        failure = ("GATE_CHANGED", "发布前复核发现门禁或评估已变化")
                    elif not evaluation["eligible"]:
                        reasons = list(evaluation["reasons"])
                        code = reasons[0] if reasons else "NOT_ELIGIBLE"
                        failure = (code, "发布前复核未通过: " + (", ".join(reasons) or code))
                    elif review_row is None or review_row["decision"] != "approved":
                        failure = ("REVIEW_REQUIRED", "发布前复核发现缺少人工批准")
                    elif review_row["id"] != row["review_id"] or not _human_passed(evaluation):
                        failure = ("APPROVAL_STALE", "发布前复核发现批准已失效")
                if failure is not None:
                    self._mark_failed(conn, row, failure[0], failure[1], False, now)
                    continue
                conn.execute(
                    "UPDATE publication_requests SET status='sending',attempts=attempts+1,sent_at=?,updated_at=? WHERE id=? AND status='queued'",
                    (now, now, row["id"]),
                )
                self.store._event(
                    conn,
                    run["id"],
                    "publication_sending",
                    {"publication_request_id": row["id"]},
                    now,
                )
                updated = conn.execute(
                    "SELECT * FROM publication_requests WHERE id=?", (row["id"],)
                ).fetchone()
                return dict(updated)

    def _apply_result(self, row: dict[str, Any], result: PromotionResult) -> None:
        status = result.status
        now = self._now_text()
        if status == "published":
            if not isinstance(result.version_id, str) or not result.version_id:
                self._finish_failed(
                    row, "PROMOTION_RESULT_INVALID", "Core 发布结果缺少版本标识", True
                )
                return
            with self.store.transaction() as conn:
                current = conn.execute(
                    "SELECT * FROM publication_requests WHERE id=?", (row["id"],)
                ).fetchone()
                if current is None or current["status"] != "sending":
                    return
                conn.execute(
                    "UPDATE publication_requests SET status='published',promote_id=COALESCE(?,promote_id),version_id=?,version_label=?,error_json=NULL,updated_at=?,finished_at=? WHERE id=?",
                    (
                        result.promotion_id,
                        result.version_id,
                        result.version_label,
                        now,
                        now,
                        row["id"],
                    ),
                )
                conn.execute(
                    "UPDATE candidates SET revision=revision+1,updated_at=? WHERE id=?",
                    (now, row["candidate_id"]),
                )
                run_id = conn.execute(
                    "SELECT run_id FROM candidates WHERE id=?", (row["candidate_id"],)
                ).fetchone()[0]
                self.store._event(
                    conn,
                    run_id,
                    "published",
                    {
                        "publication_request_id": row["id"],
                        "candidate_id": row["candidate_id"],
                        "version_id": result.version_id,
                        "version_label": result.version_label,
                        "promotion_id": result.promotion_id,
                    },
                    now,
                )
            return
        if status == "pending":
            with self.store.transaction() as conn:
                conn.execute(
                    "UPDATE publication_requests SET promote_id=COALESCE(?,promote_id),updated_at=? WHERE id=? AND status='sending'",
                    (result.promotion_id, now, row["id"]),
                )
            return
        if status == "failed":
            self._finish_failed(
                row,
                result.error_code or "PROMOTE_REJECTED",
                result.error_message or "Core 拒绝发布",
                bool(result.retryable),
                promotion_id=result.promotion_id,
            )
            return
        self._finish_failed(row, "PROMOTION_RESULT_INVALID", f"未知发布状态: {status}", True)

    def _finish_failed(
        self,
        row: dict[str, Any],
        code: str,
        message: str,
        retryable: bool,
        *,
        promotion_id: str | None = None,
    ) -> None:
        now = self._now_text()
        with self.store.transaction() as conn:
            self._mark_failed(
                conn,
                row,
                code,
                message,
                retryable,
                now,
                promotion_id=promotion_id,
                only_sending=True,
            )

    async def _send(self, row: dict[str, Any]) -> None:
        candidate = self._candidate(row["candidate_id"])
        try:
            result = await self.publisher.promote(
                candidate_id=candidate["core_candidate_id"],
                expected_digest=candidate["core_candidate_digest"],
                idempotency_key=row["promote_key"],
            )
        except PortUnavailable as exc:
            self._finish_failed(row, exc.code, exc.message, exc.retryable)
            return
        except Exception:  # noqa: BLE001 - 结果未知时保持 sending，按 promote_key 查询
            return
        self._apply_result(row, result)

    async def _poll(self, row: dict[str, Any]) -> None:
        try:
            result = await self.publisher.get_promotion(idempotency_key=row["promote_key"])
        except PortUnavailable, Exception:  # noqa: B014 - 轮询失败保持 sending 等待重试
            return
        self._apply_result(row, result)

    def _candidate(self, candidate_id: str) -> dict[str, Any]:
        with self.store._connect() as conn:
            row = conn.execute("SELECT * FROM candidates WHERE id=?", (candidate_id,)).fetchone()
        assert row is not None
        return dict(row)

    async def step(self) -> bool:
        """推进一个发送或轮询步骤；没有发布工作时返回 False。"""
        with self.store._connect() as conn:
            sending = conn.execute(
                "SELECT * FROM publication_requests WHERE status='sending' ORDER BY created_at,rowid LIMIT 1"
            ).fetchone()
        if sending is not None:
            await self._poll(dict(sending))
            return True
        claimed = self._claim_next()
        if claimed is None:
            return False
        await self._send(claimed)
        return True
