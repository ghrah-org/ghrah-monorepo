"""串行自进化 Worker：领取运行、脱敏固定证据、抽取、生成、物化、暂存与质检推进。

Worker 只执行领域代码与已注入端口，不执行 Skill 文本，不自动批准或发布。
"""

from __future__ import annotations

import asyncio
import hashlib
from dataclasses import dataclass, field
from typing import Any

from .assessment_driver import AssessmentDriver
from .domain.extract import extract_units
from .domain.materialize import MaterializeError, materialize
from .domain.models import EvolutionError, TargetRef, is_digest
from .domain.redact import redact_item
from .ports import (
    BaselineReader,
    CandidatePublisher,
    CandidateStager,
    Clock,
    EvidenceReader,
    IdStore,
    ModelExecutor,
    PortUnavailable,
    QualityChecker,
    StageRequest,
    SystemClock,
    UnavailableBaselineReader,
    UnavailableCandidatePublisher,
    UnavailableCandidateStager,
    UnavailableEvidenceReader,
    UnavailableModelExecutor,
    UnavailableQualityChecker,
    Uuid7Store,
)
from .proposing import ProposingDriver
from .store.operations import (
    candidate_rows,
    dumps,
    evidence_items_for,
    is_cancelled,
    loads,
    mark_stage_failed,
    mark_staged,
    mark_staging,
    record_candidate_invalid,
    record_candidate_materialized,
    run_row,
    set_run_stage,
)
from .store.progress import save_units
from .store.store import EvolutionStore, RunCancelledError

MAX_EVIDENCE_ITEMS = 2000
MAX_EVIDENCE_BYTES = 8 * 1024 * 1024


@dataclass(frozen=True, slots=True)
class RuntimePorts:
    """Worker 依赖的全部外部端口；生产默认全部为显式不可用实现。"""

    evidence: EvidenceReader = field(default_factory=UnavailableEvidenceReader)
    baseline: BaselineReader = field(default_factory=UnavailableBaselineReader)
    stager: CandidateStager = field(default_factory=UnavailableCandidateStager)
    quality: QualityChecker = field(default_factory=UnavailableQualityChecker)
    model: ModelExecutor = field(default_factory=UnavailableModelExecutor)
    publisher: CandidatePublisher = field(default_factory=UnavailableCandidatePublisher)


class _RunFailure(Exception):  # noqa: N818
    def __init__(self, code: str, message: str, retryable: bool = False):
        super().__init__(message)
        self.code = code
        self.message = message
        self.retryable = retryable


def _error(code: str, message: str, retryable: bool) -> dict[str, Any]:
    return {"code": code, "message": message, "retryable": retryable}


class EvolutionWorker:
    """单进程串行推进自进化运行、质检与显式发布请求。"""

    def __init__(
        self,
        store: EvolutionStore,
        *,
        ports: RuntimePorts | None = None,
        ids: IdStore | None = None,
        clock: Clock | None = None,
        evidence_page_size: int = 200,
    ):
        self.store = store
        self.ports = ports or RuntimePorts()
        self.ids: IdStore = ids or Uuid7Store()
        self.clock: Clock = clock or SystemClock()
        self.evidence_page_size = max(1, min(500, evidence_page_size))
        self.assessments = AssessmentDriver(
            store, self.ports.quality, ids=self.ids, clock=self.clock
        )
        self.proposing = ProposingDriver(
            store,
            baseline=self.ports.baseline,
            model=self.ports.model,
            ids=self.ids,
            clock=self.clock,
        )

    async def run_once(self) -> bool:
        """推进一个可执行步骤；没有待处理工作时返回 False。"""
        claimed = self.store.claim_run()
        if claimed is not None:
            await self._drive_run(claimed["id"])
            return True
        with self.store._connect() as conn:
            running = conn.execute(
                "SELECT id FROM runs WHERE status='running' ORDER BY created_at,id LIMIT 1"
            ).fetchone()
        if running is not None:
            return await self._drive_run(running["id"])
        if await self.assessments.sweep():
            return True
        from .publication import PublicationDriver

        return await PublicationDriver(self.store, self.ports.publisher, self.clock).step()

    async def drain(self, *, max_steps: int = 200) -> int:
        """在当前进程内尽量推进所有可做工作，最多执行 max_steps 个步骤。"""
        steps = 0
        while steps < max_steps:
            if not await self.run_once():
                break
            steps += 1
        return steps

    async def run_forever(
        self, *, stop: asyncio.Event | None = None, idle_seconds: float = 0.2
    ) -> None:
        """持续轮询直到 stop 事件被设置；每个循环最多推进一个步骤。"""
        while stop is None or not stop.is_set():
            worked = await self.run_once()
            if not worked:
                await asyncio.sleep(idle_seconds)

    async def _drive_run(self, run_id: str) -> bool:
        """推进运行直到等待外部轮询或终态；返回本轮是否实际做了工作。"""
        worked = False
        try:
            while True:
                run = run_row(self.store, run_id)
                if run["status"] in ("completed", "failed", "cancelled"):
                    return worked
                if run["cancel_requested"]:
                    raise RunCancelledError(run_id)
                stage = run["stage"]
                if stage == "evidence":
                    await self._stage_evidence(run)
                    worked = True
                elif stage == "extracting":
                    self._stage_extract(run)
                    worked = True
                elif stage == "proposing":
                    if not await self.proposing.drive(run):
                        return worked
                    worked = True
                elif stage == "staging":
                    await self._stage_candidates(run)
                    worked = True
                elif stage == "assessing":
                    pending, progressed = await self.assessments.drive_result(run)
                    worked = worked or progressed
                    if pending:
                        return worked
                else:
                    raise _RunFailure("INTERNAL_ERROR", f"未知运行阶段: {stage}", False)
        except RunCancelledError:
            await self.proposing.cancel_inflight(run_id)
            current = run_row(self.store, run_id)
            if current["status"] not in ("completed", "failed", "cancelled"):
                self.store.finish_run(run_id, status="cancelled", stage="cancelling")
            return True
        except _RunFailure as exc:
            self._fail_run(run_id, exc.code, exc.message, exc.retryable)
            return True
        except PortUnavailable as exc:
            self._fail_run(run_id, exc.code, exc.message, exc.retryable)
            return True
        except EvolutionError as exc:
            self._fail_run(run_id, exc.code, exc.message, False)
            return True

    def _fail_run(self, run_id: str, code: str, message: str, retryable: bool) -> None:
        current = run_row(self.store, run_id)
        if current["status"] in ("completed", "failed", "cancelled"):
            return
        self.store.finish_run(
            run_id,
            status="failed",
            stage=current["stage"],
            error=_error(code, message, retryable),
        )

    async def _stage_evidence(self, run: dict[str, Any]) -> None:
        run_id = run["id"]
        items: list[dict[str, Any]] = []
        totals: dict[str, int] = {}
        omitted = 0
        cursor: str | None = None
        seen: set[str] = set()
        raw_bytes = 0
        while True:
            if is_cancelled(self.store, run_id):
                raise RunCancelledError(run_id)
            try:
                page = await self.ports.evidence.read(
                    loads(run["source_json"]), cursor=cursor, limit=self.evidence_page_size
                )
            except PortUnavailable as exc:
                raise _RunFailure(exc.code, exc.message, exc.retryable) from exc
            omitted += int(page.omitted_count or 0)
            for raw in page.items:
                if not isinstance(raw, dict):
                    raise _RunFailure("EVIDENCE_INVALID", "证据条目必须是对象", False)
                seq = raw.get("seq")
                expected = len(items) + 1
                if not isinstance(seq, int) or isinstance(seq, bool) or seq != expected:
                    raise _RunFailure("EVIDENCE_INVALID", "证据 seq 必须从 1 开始严格递增", False)
                outcome = redact_item(raw)
                for category, count in outcome.counts.items():
                    totals[category] = totals.get(category, 0) + int(count)
                items.append(outcome.value)
                raw_bytes += len(dumps(outcome.value).encode("utf-8"))
                if len(items) > MAX_EVIDENCE_ITEMS or raw_bytes > MAX_EVIDENCE_BYTES:
                    raise _RunFailure("EVIDENCE_TOO_LARGE", "固定证据超过条数或字节预算", False)
            if page.complete:
                break
            if not page.next_cursor or page.next_cursor in seen:
                raise _RunFailure("EVIDENCE_INVALID", "证据分页游标缺失或未推进", False)
            seen.add(page.next_cursor)
            cursor = page.next_cursor
        if is_cancelled(self.store, run_id):
            raise RunCancelledError(run_id)
        self.store.save_evidence(
            run_id,
            items=items,
            redactions=totals,
            omitted_count=omitted,
            next_stage="extracting",
        )

    def _stage_extract(self, run: dict[str, Any]) -> None:
        items = evidence_items_for(self.store, run["id"])
        target = loads(run["target_json"])
        reference = TargetRef(target["id"], target["digest"], target["member"])
        units = extract_units(items, reference)
        ids = [self.ids.new_id() for _ in units]
        save_units(self.store, run["id"], units, ids)

    async def _stage_candidates(self, run: dict[str, Any]) -> None:
        run_id = run["id"]
        for candidate in candidate_rows(self.store, run_id):
            if candidate["stage_state"] != "draft":
                continue
            candidate_id = candidate["id"]
            if is_cancelled(self.store, run_id):
                raise RunCancelledError(run_id)
            try:
                baseline = await self.ports.baseline.read_baseline(
                    version_id=candidate["baseline_version_id"],
                    digest=candidate["baseline_digest"],
                    member=candidate["target_member"],
                )
            except PortUnavailable as exc:
                mark_stage_failed(self.store, candidate_id, error=exc.error_dict())
                continue
            except Exception:  # noqa: BLE001 - 端口异常映射为候选暂存失败
                error = _error("BASELINE_UNAVAILABLE", "读取基线失败", True)
                mark_stage_failed(self.store, candidate_id, error=error)
                continue
            text = bytes(baseline.text) if isinstance(baseline.text, (bytes, bytearray)) else b""
            if (
                baseline.version_id != candidate["baseline_version_id"]
                or baseline.digest != candidate["baseline_digest"]
                or baseline.member != candidate["target_member"]
                or not isinstance(baseline.text, (bytes, bytearray))
            ):
                mark_stage_failed(
                    self.store,
                    candidate_id,
                    error=_error("BASELINE_MISMATCH", "基线身份或字节不符合运行固定目标", False),
                )
                continue
            if len(text) > 65536:
                mark_stage_failed(
                    self.store,
                    candidate_id,
                    error=_error("BASELINE_TOO_LARGE", "目标成员超过 64 KiB 预算", False),
                )
                continue
            draft = loads(candidate["draft_json"])
            if is_cancelled(self.store, run_id):
                raise RunCancelledError(run_id)
            try:
                materialized = materialize(text, candidate["target_member"], draft)
            except MaterializeError as exc:
                record_candidate_invalid(
                    self.store, candidate_id, code=exc.code, message=exc.message
                )
                continue
            diff = {
                "format": "unified",
                "base_sha256": hashlib.sha256(text).hexdigest(),
                "new_sha256": materialized.patched_sha256,
                "text": materialized.diff,
            }
            record_candidate_materialized(
                self.store,
                candidate_id,
                diff=diff,
                patched_sha256=materialized.patched_sha256,
            )
            if not mark_staging(self.store, candidate_id):
                continue
            if is_cancelled(self.store, run_id):
                raise RunCancelledError(run_id)
            request = StageRequest(
                request_key="evolution:stage:" + candidate_id,
                candidate_id=candidate_id,
                run_id=run_id,
                baseline_version_id=candidate["baseline_version_id"],
                baseline_digest=candidate["baseline_digest"],
                target_member=candidate["target_member"],
                original=text,
                patched=materialized.text_bytes,
                patched_sha256=materialized.patched_sha256,
                draft=draft,
            )
            try:
                staged = await self.ports.stager.stage(request)
            except PortUnavailable as exc:
                mark_stage_failed(self.store, candidate_id, error=exc.error_dict())
                continue
            except Exception:  # noqa: BLE001 - 端口异常映射为候选暂存失败
                mark_stage_failed(
                    self.store,
                    candidate_id,
                    error=_error("STAGE_FAILED", "Core 暂存调用失败", True),
                )
                continue
            if (
                not isinstance(staged.candidate_id, str)
                or not staged.candidate_id
                or not is_digest(staged.digest)
                or list(staged.changed_paths) != [candidate["target_member"]]
                or staged.baseline_version_id != candidate["baseline_version_id"]
                or staged.baseline_digest != candidate["baseline_digest"]
            ):
                mark_stage_failed(
                    self.store,
                    candidate_id,
                    error=_error("STAGE_RESULT_INVALID", "Core 暂存返回的身份或摘要不合法", False),
                )
                continue
            mark_staged(
                self.store,
                candidate_id,
                core_candidate_id=staged.candidate_id,
                core_candidate_digest=staged.digest,
                changed_paths=list(staged.changed_paths),
            )
        set_run_stage(self.store, run_id, "assessing")
