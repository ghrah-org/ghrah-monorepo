"""单写者质检 worker：领取队列、读取快照、执行规则并 CAS 落报告。"""

from __future__ import annotations

import asyncio
import copy
import hashlib
import inspect
import json
import logging

from ..domain.advisor import RESPONSE_SCHEMA, RUBRIC, AdvisorInput, build_advisor_inputs
from ..domain.models import SnapshotView, SubjectRef
from ..domain.policies import Policy, get_policy
from ..domain.report import AdvisorOutcome, build_report, initial_advisor
from ..domain.rules import evaluate_deterministic
from ..ports import (
    AdvisorGateway,
    AdvisorRequest,
    Clock,
    IdStore,
    SnapshotError,
    SnapshotReader,
    UnavailableAdvisorGateway,
)
from .advisor_runtime import AdvisorCoordinator
from .store import QualityStore, encode_report

LOGGER = logging.getLogger(__name__)
ADVISOR_PURPOSE = "quality.skill.review.v1"
ADVISOR_RESPONSE_NAME = "quality_advisor_v1"


class QualityWorker:
    """每个质检实例只运行一个 worker；阶段重做不产生半份报告。"""

    def __init__(
        self,
        store: QualityStore,
        clock: Clock,
        ids: IdStore,
        snapshots: SnapshotReader,
        *,
        advisors: AdvisorGateway | None = None,
    ):
        self.store = store
        self.clock = clock
        self.ids = ids
        self.snapshots = snapshots
        self.advisors = advisors
        gateway = advisors if advisors is not None else UnavailableAdvisorGateway()
        self.advisor_runtime = AdvisorCoordinator(store, clock, gateway)

    def _fail_advisor_unavailable(self, inspection_id: str, revision: int) -> bool:
        """没有受管模型端口时终止待审检查，保留重试入口而不伪装成报告。"""
        self._fail(
            inspection_id,
            revision,
            "ADVISOR_UNAVAILABLE",
            "受管模型执行端口未配置，无法完成文本顾问审阅",
            True,
        )
        return True

    def _failed_outcome(self, error_code: str) -> AdvisorOutcome:
        return AdvisorOutcome(status="failed", error_code=error_code)

    def _advisor_request(
        self, row: dict[str, object], bundle_members: tuple[AdvisorInput, ...], policy: Policy
    ) -> AdvisorRequest:
        inspection_id = str(row["id"])
        material = f"{inspection_id}:{row.get('request_digest', '')}"
        request_key = "quality-advisor-" + hashlib.sha256(material.encode("utf-8")).hexdigest()
        payload = {
            "policy": policy.policy_id,
            "members": [item.to_dict() for item in bundle_members],
        }
        return AdvisorRequest(
            client_request_key=request_key,
            purpose=ADVISOR_PURPOSE,
            inspection_id=inspection_id,
            system_prompt=RUBRIC,
            user_content=json.dumps(
                payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")
            ),
            response_schema=copy.deepcopy(RESPONSE_SCHEMA),
            max_output_tokens=int(policy.advisor["max_output_tokens"]),
            timeout_seconds=int(policy.advisor["timeout_seconds"]),
        )

    def _settle_cancel(self, inspection_id: str) -> None:
        row = self.store.get_inspection(inspection_id)
        if row is not None and row["status"] == "running" and row["cancel_requested"]:
            self.store.mark_cancelled(inspection_id, int(row["revision"]), self.clock.now())

    def _fail(
        self, inspection_id: str, revision: int, code: str, message: str, retryable: bool
    ) -> None:
        error = {"code": code, "message": message, "retryable": retryable}
        if not self.store.mark_failed(inspection_id, revision, error, self.clock.now()):
            self._settle_cancel(inspection_id)

    def _finish(
        self,
        *,
        inspection_id: str,
        revision: int,
        subject: SubjectRef,
        policy: Policy,
        deterministic: object,
        advisor: AdvisorOutcome,
        budget_exceeded: bool = False,
    ) -> bool:
        report = build_report(
            inspection_id=inspection_id,
            report_id=self.ids.new_id(),
            subject=subject,
            policy=policy,
            deterministic=deterministic,
            advisor=advisor,
            created_at=self.clock.now(),
            text_budget_exceeded=budget_exceeded,
        )
        saved = self.store.finalize_with_report(
            inspection_id=inspection_id,
            expected_revision=revision,
            report_id=report["report_id"],
            report=report,
            report_json=encode_report(report),
            now=self.clock.now(),
        )
        if not saved:
            self._settle_cancel(inspection_id)
        return saved

    async def _open_snapshot(self, subject: SubjectRef) -> SnapshotView:
        """兼容测试用同步快照端口与经 Kernel 的异步真实适配器。"""
        snapshot = self.snapshots.open(subject)
        if inspect.isawaitable(snapshot):
            return await snapshot
        return snapshot

    async def _snapshot_and_outcome(
        self, row: dict[str, object], policy: Policy
    ) -> tuple[SubjectRef, object, SnapshotView] | None:
        """按已持久化身份重读一次不可变快照，并重做纯确定性规则用于恢复报告。"""
        inspection_id = str(row["id"])
        revision = int(row["revision"])
        subject = SubjectRef(
            str(row["subject_kind"]), str(row["subject_id"]), str(row["subject_digest"])
        )
        try:
            snapshot: SnapshotView = await self._open_snapshot(subject)
        except SnapshotError as exc:
            self._fail(inspection_id, revision, exc.code, exc.message, exc.retryable)
            return None
        if snapshot.subject != subject or snapshot.canonical_digest != subject.digest:
            self._fail(
                inspection_id,
                revision,
                "SUBJECT_DIGEST_MISMATCH",
                "Core 返回的快照身份或摘要与请求不一致",
                False,
            )
            return None
        return subject, evaluate_deterministic(inspection_id, snapshot, policy), snapshot

    async def _resume_advisor(self, row: dict[str, object]) -> bool:
        inspection_id = str(row["id"])
        revision = int(row["revision"])
        try:
            policy = get_policy(str(row["policy_id"]))
            if policy is None:
                self._fail(inspection_id, revision, "POLICY_NOT_FOUND", "检查策略已不存在", False)
                return True
            if self.advisors is None:
                return self._fail_advisor_unavailable(inspection_id, revision)
            restored = await self._snapshot_and_outcome(row, policy)
            if restored is None:
                return True
            subject, outcome, snapshot = restored
            bundle = build_advisor_inputs(
                snapshot,
                outcome.evaluated_members,
                max_text_bytes=int(policy.limits["max_advisor_text_bytes"]),
            )
            step = await self.advisor_runtime.advance(
                inspection_id,
                request=None,
                members=bundle.members,
                max_findings=int(policy.advisor["max_findings"]),
            )
            if step.pending:
                return False
            if step.cancelled:
                self._settle_cancel(inspection_id)
                return True
            if step.outcome is None:
                return True
            next_revision = self.store.set_stage(
                inspection_id, revision, "advisor", "finalizing", self.clock.now()
            )
            if next_revision is None:
                self._settle_cancel(inspection_id)
                return True
            self._finish(
                inspection_id=inspection_id,
                revision=next_revision,
                subject=subject,
                policy=policy,
                deterministic=outcome,
                advisor=step.outcome,
            )
            return True
        except asyncio.CancelledError:
            raise
        except Exception:
            LOGGER.exception("质检 worker 恢复顾问阶段失败 inspection_id=%s", inspection_id)
            current = self.store.get_inspection(inspection_id)
            if current is not None and current["status"] == "running":
                self._fail(
                    inspection_id,
                    int(current["revision"]),
                    "INTERNAL_ERROR",
                    "质检内部处理失败",
                    True,
                )
            return True

    async def run_once(self) -> bool:
        """推进一个到期顾问作业或领取新排队检查；暂未完成返回 False。"""
        now = self.clock.now()
        resumable = self.store.next_advisor_inspection(now)
        if resumable is not None:
            return await self._resume_advisor(resumable)
        row = self.store.claim_next(now)
        if row is None:
            return False
        inspection_id = str(row["id"])
        revision = int(row["revision"])
        try:
            policy = get_policy(str(row["policy_id"]))
            if policy is None:
                self._fail(inspection_id, revision, "POLICY_NOT_FOUND", "检查策略已不存在", False)
                return True
            restored = await self._snapshot_and_outcome(row, policy)
            if restored is None:
                return True
            subject, outcome, snapshot = restored
            next_revision = self.store.set_stage(
                inspection_id, revision, "fetching", "deterministic", self.clock.now()
            )
            if next_revision is None:
                self._settle_cancel(inspection_id)
                return True
            revision = next_revision
            advisor = initial_advisor(policy, outcome)
            budget_exceeded = False
            if advisor.status == "running":
                if self.advisors is None:
                    return self._fail_advisor_unavailable(inspection_id, revision)
                next_revision = self.store.set_stage(
                    inspection_id, revision, "deterministic", "advisor", self.clock.now()
                )
                if next_revision is None:
                    self._settle_cancel(inspection_id)
                    return True
                revision = next_revision
                bundle = build_advisor_inputs(
                    snapshot,
                    outcome.evaluated_members,
                    max_text_bytes=int(policy.limits["max_advisor_text_bytes"]),
                )
                if not bundle.members:
                    budget_exceeded = bool(bundle.omitted_members)
                    advisor = self._failed_outcome(
                        "TEXT_BUDGET_EXCEEDED" if budget_exceeded else "NO_ELIGIBLE_MEMBERS"
                    )
                elif not bundle.complete_for_scope:
                    budget_exceeded = True
                    advisor = self._failed_outcome("TEXT_BUDGET_EXCEEDED")
                else:
                    request = self._advisor_request(row, bundle.members, policy)
                    step = await self.advisor_runtime.advance(
                        inspection_id,
                        request=request,
                        members=bundle.members,
                        max_findings=int(policy.advisor["max_findings"]),
                    )
                    if step.pending:
                        return False
                    if step.cancelled:
                        self._settle_cancel(inspection_id)
                        return True
                    advisor = (
                        step.outcome
                        if step.outcome is not None
                        else self._failed_outcome("MODEL_FAILED")
                    )
                next_revision = self.store.set_stage(
                    inspection_id, revision, "advisor", "finalizing", self.clock.now()
                )
                if next_revision is None:
                    self._settle_cancel(inspection_id)
                    return True
                revision = next_revision
            else:
                next_revision = self.store.set_stage(
                    inspection_id, revision, "deterministic", "finalizing", self.clock.now()
                )
                if next_revision is None:
                    self._settle_cancel(inspection_id)
                    return True
                revision = next_revision
            self._finish(
                inspection_id=inspection_id,
                revision=revision,
                subject=subject,
                policy=policy,
                deterministic=outcome,
                advisor=advisor,
                budget_exceeded=budget_exceeded,
            )
            return True
        except asyncio.CancelledError:
            raise
        except Exception:
            LOGGER.exception("质检 worker 处理失败 inspection_id=%s", inspection_id)
            current = self.store.get_inspection(inspection_id)
            if current is not None and current["status"] == "running":
                self._fail(
                    inspection_id,
                    int(current["revision"]),
                    "INTERNAL_ERROR",
                    "质检内部处理失败",
                    True,
                )
            return True

    async def run_forever(
        self, poll_seconds: float = 0.25, poll_max_seconds: float | None = None
    ) -> None:
        """常驻轮询；由服务生命周期任务负责取消和收尾，空闲时按上限退避。"""
        maximum = poll_seconds if poll_max_seconds is None else max(poll_seconds, poll_max_seconds)
        delay = poll_seconds
        while True:
            try:
                processed = await self.run_once()
            except asyncio.CancelledError:
                raise
            except Exception:
                LOGGER.exception("质检 worker 轮询失败")
                processed = False
            if processed:
                delay = poll_seconds
            else:
                await asyncio.sleep(delay)
                delay = min(maximum, delay * 2)


def describe_event(payload: dict[str, object]) -> str:
    """生成不含业务正文的结构化诊断描述。"""
    return json.dumps(
        {"inspection_id": payload.get("inspection_id"), "stage": payload.get("stage")},
        separators=(",", ":"),
    )
