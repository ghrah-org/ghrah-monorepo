# ruff: noqa: E501
"""已暂存候选的独立质检驱动与门禁落库；不执行 Skill 文本。"""

from __future__ import annotations

from typing import Any

from .domain.policies import get_policy
from .ports import (
    Clock,
    IdStore,
    PortUnavailable,
    QualityChecker,
    QualityInspection,
    SystemClock,
    Uuid7Store,
)
from .store.gate_ops import (
    assessment_dict,
    compute_gate,
    gate_for_assessment,
    insert_gate,
    latest_assessment,
    latest_gate,
)
from .store.operations import (
    candidate_row,
    candidate_rows,
    insert_assessment,
    is_cancelled,
    new_submit_key,
    run_row,
    update_assessment,
)
from .store.store import EvolutionStore, RunCancelledError


class AssessmentDriver:
    """对 staged 候选提交/轮询 Quality，并把终态评估转换为即时门禁。"""

    def __init__(
        self,
        store: EvolutionStore,
        checker: QualityChecker,
        *,
        ids: IdStore | None = None,
        clock: Clock | None = None,
    ):
        self.store = store
        self.checker = checker
        self.ids: IdStore = ids or Uuid7Store()
        self.clock: Clock = clock or SystemClock()

    async def drive(self, run: dict[str, Any]) -> bool:
        """推进一次运行下所有候选的评估，返回是否仍有待完成项。"""
        pending, _ = await self.drive_result(run)
        return pending

    async def drive_result(self, run: dict[str, Any]) -> tuple[bool, bool]:
        """推进评估，返回（是否仍有待完成项，本轮是否实际改变或提交了工作）。"""
        run_id = run["id"]
        progressed = False
        for candidate in candidate_rows(self.store, run_id):
            if candidate["stage_state"] != "staged":
                continue
            if is_cancelled(self.store, run_id):
                raise RunCancelledError(run_id)
            with self.store._connect() as conn:
                assessment = latest_assessment(conn, candidate["id"])
                gate = latest_gate(conn, candidate["id"])
            if assessment is None:
                assessment_id = self.ids.new_id()
                insert_assessment(
                    self.store,
                    assessment_id=assessment_id,
                    candidate_id=candidate["id"],
                    seq=1,
                    submit_key=new_submit_key(candidate["id"], assessment_id),
                )
                progressed = True
                with self.store._connect() as conn:
                    row = conn.execute(
                        "SELECT * FROM assessments WHERE id=?", (assessment_id,)
                    ).fetchone()
                assert row is not None
                assessment = assessment_dict(row)
                gate = None
            if assessment["status"] in ("submitting", "pending"):
                progressed = await self._advance(run, candidate, assessment) or progressed
                with self.store._connect() as conn:
                    refreshed_row = conn.execute(
                        "SELECT * FROM assessments WHERE id=?", (assessment["id"],)
                    ).fetchone()
                if refreshed_row is not None:
                    refreshed = assessment_dict(refreshed_row)
                    if refreshed["status"] not in ("submitting", "pending") and (
                        gate is None or gate.get("assessment_id") != refreshed["id"]
                    ):
                        self._ensure_gate(candidate, refreshed, run)
                        progressed = True
            elif gate is None or gate.get("assessment_id") != assessment["id"]:
                self._ensure_gate(candidate, assessment, run)
                progressed = True
        pending = False
        for candidate in candidate_rows(self.store, run_id):
            if candidate["stage_state"] != "staged":
                continue
            with self.store._connect() as conn:
                latest = latest_assessment(conn, candidate["id"])
            if latest is None or latest["status"] in ("submitting", "pending"):
                pending = True
        if not pending:
            self.store.finish_run(run_id, status="completed", stage="assessing")
            progressed = True
        return pending, progressed

    async def sweep(self) -> bool:
        """推进一条残留待质检，仅在状态推进或提交了远端工作时返回 True。"""
        with self.store._connect() as conn:
            row = conn.execute(
                "SELECT a.id FROM assessments a JOIN candidates c ON c.id=a.candidate_id JOIN runs r ON r.id=c.run_id WHERE a.status IN ('submitting','pending') AND c.stage_state='staged' AND r.status='completed' AND r.cancel_requested=0 ORDER BY a.created_at,a.seq LIMIT 1"
            ).fetchone()
        if row is None:
            return False
        with self.store._connect() as conn:
            arow = conn.execute("SELECT * FROM assessments WHERE id=?", (row["id"],)).fetchone()
        assert arow is not None
        assessment = assessment_dict(arow)
        candidate = candidate_row(self.store, assessment["candidate_id"])
        run = run_row(self.store, candidate["run_id"])
        progressed = await self._advance(run, candidate, assessment)
        with self.store._connect() as conn:
            refreshed = conn.execute(
                "SELECT * FROM assessments WHERE id=?", (assessment["id"],)
            ).fetchone()
        assert refreshed is not None
        current = assessment_dict(refreshed)
        if current["status"] not in ("submitting", "pending"):
            with self.store._connect() as conn:
                existing = gate_for_assessment(conn, candidate["id"], current["id"])
            if existing is None:
                self._ensure_gate(candidate, current, run)
                progressed = True
        return progressed

    def _ensure_gate(
        self,
        candidate: dict[str, Any],
        assessment: dict[str, Any],
        run: dict[str, Any],
    ) -> None:
        with self.store._connect() as conn:
            existing = gate_for_assessment(conn, candidate["id"], assessment["id"])
        if existing is not None:
            return
        if run["cancel_requested"] or run["status"] == "cancelled":
            return
        gate_id = self.ids.new_id()
        evaluation = compute_gate(
            candidate=candidate,
            run=run,
            assessment=assessment,
            gate_row=None,
            review_row=None,
            now=self.clock.now(),
            evaluation_id=gate_id,
        )
        insert_gate(
            self.store,
            gate_id=gate_id,
            candidate_id=candidate["id"],
            assessment_id=assessment["id"],
            evaluation=evaluation,
        )

    async def _advance(
        self,
        run: dict[str, Any],
        candidate: dict[str, Any],
        assessment: dict[str, Any],
    ) -> bool:
        if is_cancelled(self.store, run["id"]):
            return False
        checker = self.checker
        if assessment["status"] == "submitting":
            policy = get_policy(run["policy_id"])
            assert policy is not None
            subject = {
                "kind": "ability_candidate",
                "id": candidate["core_candidate_id"],
                "digest": candidate["core_candidate_digest"],
            }
            try:
                inspection = await checker.submit(
                    submit_key=assessment["submit_key"],
                    subject=subject,
                    policy_id=policy.quality_policy_id,
                )
            except PortUnavailable as exc:
                return self._failed(assessment, "QUALITY_UNAVAILABLE", exc.message)
            except Exception:  # noqa: BLE001 - 质检提交异常映射为明确失败
                return self._failed(assessment, "QUALITY_UNAVAILABLE", "质检提交失败")
        else:
            inspection_id = assessment.get("inspection_id")
            if not inspection_id:
                return self._failed(assessment, "QUALITY_UNAVAILABLE", "质检缺少 inspection_id")
            try:
                inspection = await checker.get(inspection_id)
            except Exception:  # noqa: BLE001 - 轮询异常保留 pending 等待重试
                return False
        if is_cancelled(self.store, run["id"]):
            return False
        return self._apply(assessment, inspection)

    def _apply(self, assessment: dict[str, Any], inspection: QualityInspection) -> bool:
        assessment_id = assessment["id"]
        inspection_id = getattr(inspection, "inspection_id", None) or assessment.get(
            "inspection_id"
        )
        status = inspection.status
        if status in ("submitting", "pending", "running", "queued"):
            if inspection_id and not assessment.get("inspection_id"):
                update_assessment(
                    self.store, assessment_id, status="pending", inspection_id=inspection_id
                )
                return assessment.get("status") != "pending" or not assessment.get("inspection_id")
            return False
        if status in ("passed", "rejected", "inconclusive") and isinstance(inspection.report, dict):
            update_assessment(
                self.store,
                assessment_id,
                status=status,
                inspection_id=inspection_id,
                report=inspection.report,
                finished=True,
            )
            return True
        code = inspection.error_code or (
            "QUALITY_UNAVAILABLE" if status not in ("failed", "cancelled") else "QUALITY_FAILED"
        )
        return self._failed(
            assessment,
            code,
            inspection.error_message or "质检未产生有效报告",
            inspection_id=inspection_id,
        )

    def _failed(
        self,
        assessment: dict[str, Any],
        code: str,
        message: str,
        *,
        inspection_id: str | None = None,
    ) -> bool:
        update_assessment(
            self.store,
            assessment["id"],
            status="failed",
            inspection_id=inspection_id or assessment.get("inspection_id"),
            error_code=code,
            error_message=message,
            finished=True,
        )
        return True
