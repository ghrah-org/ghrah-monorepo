"""可恢复的顾问作业推进器：持久化提交键、异步查回、取消与有限轮询。"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from ..domain.advisor import AdvisorInput
from ..domain.report import AdvisorOutcome
from ..ports import (
    AdvisorExecutionError,
    AdvisorGateway,
    AdvisorInvocation,
    AdvisorRequest,
    Clock,
)
from .advisor_protocol import (
    advisor_request_digest,
    encode_advisor_request,
    failed_outcome,
    mapped_error_code,
    parse_success,
    terminal_outcome,
    valid_invocation,
)
from .store import QualityStore

LOGGER = logging.getLogger(__name__)
_POLL_DELAY = timedelta(milliseconds=500)
_IN_FLIGHT = frozenset({"queued", "running"})
_TERMINAL = frozenset({"succeeded", "failed", "cancelled"})


@dataclass(frozen=True, slots=True)
class AdvisorStep:
    """一次推进结果：仍在等待、已被取消，或得到可写入报告的顾问结果。"""

    pending: bool
    outcome: AdvisorOutcome | None = None
    cancelled: bool = False


class AdvisorCoordinator:
    """把同步 Worker 的一次推进映射到持久化异步模型网关。"""

    def __init__(self, store: QualityStore, clock: Clock, gateway: AdvisorGateway) -> None:
        self.store = store
        self.clock = clock
        self.gateway = gateway

    def _record_failure(
        self,
        inspection_id: str,
        code: str,
        *,
        now: datetime,
        invocation_id: str | None = None,
        model: str | None = None,
        usage: dict[str, Any] | None = None,
    ) -> AdvisorStep:
        outcome = failed_outcome(code, invocation_id=invocation_id, model=model, usage=usage)
        self.store.finish_advisor_job(
            inspection_id,
            status="failed",
            now=now,
            output_json=json.dumps({"model": outcome.model}) if outcome.model else None,
            usage_json=json.dumps(outcome.usage, ensure_ascii=False) if outcome.usage else None,
            error_code=code,
        )
        return AdvisorStep(False, outcome)

    def _from_exception(self, inspection_id: str, error: AdvisorExecutionError) -> AdvisorStep:
        return self._record_failure(
            inspection_id,
            mapped_error_code(error.code),
            now=self.clock.now(),
            invocation_id=error.model_call_id if isinstance(error.model_call_id, str) else None,
            model=error.model if isinstance(error.model, str) else None,
            usage=error.usage if isinstance(error.usage, dict) else None,
        )

    def _schedule(self, inspection_id: str, now: datetime) -> AdvisorStep:
        self.store.schedule_advisor_poll(inspection_id, now=now, next_poll_at=now + _POLL_DELAY)
        return AdvisorStep(True)

    def _persist_result(
        self,
        inspection_id: str,
        outcome: AdvisorOutcome,
        *,
        persist: bool,
        raw_text: str | None = None,
        cancelled: bool = False,
    ) -> AdvisorStep:
        if persist:
            if outcome.status == "succeeded":
                state, output = "succeeded", {"raw_text": raw_text, "model": outcome.model}
            else:
                state = "cancelled" if cancelled else "failed"
                output = {"model": outcome.model} if outcome.model else None
            self.store.finish_advisor_job(
                inspection_id,
                status=state,
                now=self.clock.now(),
                output_json=json.dumps(output, ensure_ascii=False) if output else None,
                usage_json=json.dumps(outcome.usage, ensure_ascii=False) if outcome.usage else None,
                error_code=outcome.error_code,
            )
        return AdvisorStep(False, outcome)

    def _from_terminal(
        self,
        inspection_id: str,
        invocation: AdvisorInvocation,
        *,
        members: tuple[AdvisorInput, ...],
        max_findings: int,
        persist: bool,
    ) -> AdvisorStep:
        outcome = terminal_outcome(
            invocation,
            inspection_id=inspection_id,
            members=members,
            max_findings=max_findings,
        )
        raw_text = invocation.output_text if isinstance(invocation.output_text, str) else None
        return self._persist_result(
            inspection_id,
            outcome,
            persist=persist,
            raw_text=raw_text,
            cancelled=invocation.status == "cancelled",
        )

    def _from_raw_success(
        self,
        inspection_id: str,
        *,
        invocation_id: str,
        raw_text: str,
        model: str | None,
        usage: dict[str, Any] | None,
        members: tuple[AdvisorInput, ...],
        max_findings: int,
        persist: bool,
    ) -> AdvisorStep:
        outcome = parse_success(
            invocation_id,
            raw_text=raw_text,
            model=model,
            usage=usage,
            inspection_id=inspection_id,
            members=members,
            max_findings=max_findings,
        )
        return self._persist_result(inspection_id, outcome, persist=persist, raw_text=raw_text)

    @staticmethod
    def _load_request(job: dict[str, object]) -> AdvisorRequest:
        raw = json.loads(str(job["request_json"]))
        return AdvisorRequest(
            client_request_key=str(job["submit_key"]),
            purpose=str(raw["purpose"]),
            inspection_id=str(job["inspection_id"]),
            system_prompt=str(raw["system_prompt"]),
            user_content=str(raw["user_content"]),
            response_schema=dict(raw["response_schema"]),
            max_output_tokens=int(raw["max_output_tokens"]),
            timeout_seconds=int(raw["timeout_seconds"]),
        )

    def _resume_terminal(
        self,
        job: dict[str, object],
        *,
        members: tuple[AdvisorInput, ...],
        max_findings: int,
    ) -> AdvisorStep:
        inspection_id = str(job["inspection_id"])
        status = job["status"]
        usage_raw = job.get("usage_json")
        usage = json.loads(str(usage_raw)) if isinstance(usage_raw, str) else None
        output = json.loads(str(job["output_json"])) if job.get("output_json") else {}
        model = output.get("model") if isinstance(output, dict) else None
        invocation_id = job.get("invocation_id")
        iid = invocation_id if isinstance(invocation_id, str) else None
        clean_model = model if isinstance(model, str) else None
        clean_usage = usage if isinstance(usage, dict) else None
        if status == "succeeded" and iid is not None:
            raw = output.get("raw_text") if isinstance(output, dict) else None
            if isinstance(raw, str):
                return self._from_raw_success(
                    inspection_id,
                    invocation_id=iid,
                    raw_text=raw,
                    model=clean_model,
                    usage=clean_usage,
                    members=members,
                    max_findings=max_findings,
                    persist=False,
                )
            return AdvisorStep(
                False,
                failed_outcome("BAD_MODEL_OUTPUT", invocation_id=iid, model=model, usage=usage),
            )
        if status == "cancelled":
            return AdvisorStep(False, failed_outcome("MODEL_CANCELLED", invocation_id=iid))
        code = job.get("error_code")
        return AdvisorStep(
            False,
            failed_outcome(
                str(code) if code else "MODEL_FAILED",
                invocation_id=iid,
                model=clean_model,
                usage=clean_usage,
            ),
        )

    async def _cancel_remote(self, job: dict[str, object]) -> None:
        invocation_id = job.get("invocation_id")
        if isinstance(invocation_id, str) and invocation_id:
            try:
                await self.gateway.cancel(invocation_id)
            except Exception:
                LOGGER.warning(
                    "取消远端模型调用失败，仅记录结果未知 invocation_id=%s", invocation_id
                )

    async def _timeout(
        self,
        job: dict[str, object],
        *,
        members: tuple[AdvisorInput, ...],
        max_findings: int,
    ) -> AdvisorStep:
        inspection_id = str(job["inspection_id"])
        inv_id = job.get("invocation_id")
        if isinstance(inv_id, str) and inv_id and job["status"] == "submitted":
            await self._cancel_remote(job)
            try:
                late = await self.gateway.get(inv_id)
            except Exception:
                late = None
            if isinstance(late, AdvisorInvocation) and late.status == "succeeded":
                if not isinstance(late.output_text, str):
                    return self._record_failure(
                        inspection_id,
                        "BAD_MODEL_OUTPUT",
                        now=self.clock.now(),
                        invocation_id=inv_id,
                    )
                return self._from_raw_success(
                    inspection_id,
                    invocation_id=inv_id,
                    raw_text=late.output_text,
                    model=late.model,
                    usage=late.usage,
                    members=members,
                    max_findings=max_findings,
                    persist=True,
                )
        return self._record_failure(
            inspection_id,
            "ADVISOR_TIMEOUT",
            now=self.clock.now(),
            invocation_id=inv_id if isinstance(inv_id, str) else None,
        )

    def _deadline_passed(self, job: dict[str, object], timeout_seconds: int) -> bool:
        if timeout_seconds <= 0:
            return True
        created = datetime.fromisoformat(str(job["created_at"]))
        return self.clock.now() >= created + timedelta(seconds=timeout_seconds)

    async def advance(
        self,
        inspection_id: str,
        *,
        request: AdvisorRequest | None,
        members: tuple[AdvisorInput, ...],
        max_findings: int,
    ) -> AdvisorStep:
        """创建或恢复唯一作业并推进一次；终态先落作业，再允许 Worker 写报告。"""
        now = self.clock.now()
        job = self.store.get_advisor_job(inspection_id)
        if job is None:
            if request is None:
                return self._record_failure(inspection_id, "MODEL_FAILED", now=now)
            raw_request = encode_advisor_request(request)
            job = self.store.ensure_advisor_job(
                inspection_id=inspection_id,
                submit_key=request.client_request_key,
                request_digest=advisor_request_digest(raw_request),
                request_json=raw_request,
                now=now,
            )
        try:
            request = self._load_request(job)
        except KeyError, TypeError, ValueError:
            return self._record_failure(inspection_id, "MODEL_FAILED", now=now)
        inspection = self.store.get_inspection(inspection_id)
        if inspection is None or inspection["status"] != "running":
            return AdvisorStep(False, None)
        if inspection["cancel_requested"]:
            await self._cancel_remote(job)
            self.store.finish_advisor_job(
                inspection_id,
                status="cancelled",
                now=self.clock.now(),
                error_code="INSPECTION_CANCELLED",
            )
            return AdvisorStep(False, cancelled=True)
        if job["status"] in _TERMINAL:
            return self._resume_terminal(job, members=members, max_findings=max_findings)
        if self._deadline_passed(job, request.timeout_seconds):
            return await self._timeout(job, members=members, max_findings=max_findings)
        try:
            if job["status"] == "pending_submit":
                invocation: AdvisorInvocation | None = None
                try:
                    found = await self.gateway.lookup(request.client_request_key)
                    if found is not None:
                        invocation = found
                except AdvisorExecutionError as exc:
                    if exc.code == "UNKNOWN":
                        return self._schedule(inspection_id, now)
                    raise
                if invocation is None:
                    invocation = await self.gateway.submit(request)
                if not valid_invocation(invocation):
                    return self._record_failure(inspection_id, "MODEL_FAILED", now=now)
                assert isinstance(invocation, AdvisorInvocation)
                saved = self.store.save_advisor_invocation(
                    inspection_id,
                    invocation.invocation_id,
                    now=now,
                    next_poll_at=now + _POLL_DELAY,
                    from_submit=True,
                )
                if not saved:
                    return AdvisorStep(False, None)
                if invocation.status in _TERMINAL:
                    return self._from_terminal(
                        inspection_id,
                        invocation,
                        members=members,
                        max_findings=max_findings,
                        persist=True,
                    )
                return AdvisorStep(True)
            invocation_id = job.get("invocation_id")
            if job["status"] != "submitted" or not isinstance(invocation_id, str):
                return self._record_failure(inspection_id, "MODEL_FAILED", now=now)
            current = await self.gateway.get(invocation_id)
            if not valid_invocation(current) or current.invocation_id != invocation_id:
                return self._record_failure(
                    inspection_id, "MODEL_FAILED", now=now, invocation_id=invocation_id
                )
            assert isinstance(current, AdvisorInvocation)
            if current.status in _IN_FLIGHT:
                self.store.save_advisor_invocation(
                    inspection_id,
                    invocation_id,
                    now=now,
                    next_poll_at=now + _POLL_DELAY,
                    from_submit=False,
                )
                return AdvisorStep(True)
            return self._from_terminal(
                inspection_id,
                current,
                members=members,
                max_findings=max_findings,
                persist=True,
            )
        except AdvisorExecutionError as exc:
            if exc.code == "UNKNOWN":
                return self._schedule(inspection_id, now)
            return self._from_exception(inspection_id, exc)
        except Exception:
            LOGGER.exception("模型网关协议异常 inspection_id=%s", inspection_id)
            return self._record_failure(inspection_id, "MODEL_FAILED", now=now)
