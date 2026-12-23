"""文本顾问网关与 worker 的可恢复作业、归约和失败隔离测试。"""

from __future__ import annotations

import asyncio
import hashlib
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from ghrah_quality.app import InspectionService
from ghrah_quality.domain.advisor import REDACTED, RESPONSE_SCHEMA, RUBRIC, RUBRIC_VERSION
from ghrah_quality.domain.models import SnapshotEntry, SnapshotView, SubjectRef, sha256_digest
from ghrah_quality.domain.policies import REVIEWED_TEXT_V1
from ghrah_quality.ports import (
    AdvisorExecutionError,
    AdvisorInvocation,
    AdvisorRequest,
)
from ghrah_quality.runtime.bootstrap import build_runtime
from ghrah_quality.runtime.store import QualityStore
from ghrah_quality.runtime.worker import QualityWorker

MEMBER = "skills/reply-tone/SKILL.md"
DESCRIPTION = "处理退款申请时核对订单与政策，给出清晰、可执行且有边界和停止条件的客服回复流程。"
SKILL = (
    f"---\nname: reply-tone\ndescription: {DESCRIPTION}\n---\n\n"
    "# 流程\n\n1. 核对订单。\n2. 给出答复。\n\n调试密钥：sk-test1234567890abcdef\n"
).encode()
SUBJECT = SubjectRef("ability_candidate", "cand_advisor_worker", sha256_digest({"candidate": "w"}))
BODY = {
    "idempotency_key": "req_advisor_worker_001",
    "subject": SUBJECT.to_dict(),
    "policy_id": "reviewed_text.v1",
}


class FakeClock:
    def __init__(self) -> None:
        self.current = datetime(2026, 12, 22, 8, 0, tzinfo=UTC)

    def now(self) -> datetime:
        return self.current

    def advance(self, **delta: float) -> None:
        self.current += timedelta(**delta)


class FakeIds:
    def __init__(self) -> None:
        self.count = 0

    def new_id(self) -> str:
        self.count += 1
        return f"id_{self.count:04d}"


class FakeSnapshots:
    def __init__(self, entries: tuple[SnapshotEntry, ...] | None = None) -> None:
        self.entries = entries or (
            SnapshotEntry(MEMBER, hashlib.sha256(SKILL).hexdigest(), SKILL),
            SnapshotEntry("scripts/ignored.py", "b" * 64, b"print('never read')"),
        )

    def open(self, subject: SubjectRef) -> SnapshotView:
        return SnapshotView(subject, subject.digest, self.entries)


class FakeGateway:
    """可编程的共享模型网关替身，默认异步受理并由 get 返回终态。"""

    def __init__(
        self,
        *,
        result: AdvisorInvocation | None = None,
        submit_error: Exception | None = None,
        lose_first_submit: bool = False,
        late_result: AdvisorInvocation | None = None,
    ) -> None:
        self.result = result
        self.submit_error = submit_error
        self.lose_first_submit = lose_first_submit
        self.late_result = late_result
        self.requests: list[AdvisorRequest] = []
        self.accepted: dict[str, AdvisorInvocation] = {}
        self.cancelled: list[str] = []
        self.get_calls = 0
        self.invocation_id = result.invocation_id if result is not None else "inv_0001"

    async def submit(self, request: AdvisorRequest) -> AdvisorInvocation:
        self.requests.append(request)
        if self.submit_error is not None:
            if (
                self.lose_first_submit
                and isinstance(self.submit_error, AdvisorExecutionError)
                and self.submit_error.code == "UNKNOWN"
            ):
                accepted = self.result or AdvisorInvocation(self.invocation_id, "running")
                self.accepted[request.client_request_key] = accepted
            raise self.submit_error
        if self.lose_first_submit:
            accepted = self.result or AdvisorInvocation(self.invocation_id, "running")
            self.accepted[request.client_request_key] = accepted
            raise AdvisorExecutionError("UNKNOWN", "受理应答丢失")
        return AdvisorInvocation(self.invocation_id, "running")

    async def lookup(self, client_request_key: str) -> AdvisorInvocation | None:
        return self.accepted.get(client_request_key)

    async def get(self, invocation_id: str) -> AdvisorInvocation:
        self.get_calls += 1
        if self.result is not None:
            return self.result
        return AdvisorInvocation(invocation_id, "running")

    async def cancel(self, invocation_id: str) -> None:
        self.cancelled.append(invocation_id)
        if self.late_result is not None:
            self.result = self.late_result


def _reply(
    *,
    severity: str = "low",
    member: str = MEMBER,
    summary: str = "流程表达清楚，可读性良好。",
) -> str:
    payload = {
        "summary": summary,
        "findings": [
            {
                "code": "WEAK_DESCRIPTION",
                "severity": severity,
                "member": member,
                "section": "description",
                "excerpt": "1. 核对订单。",
                "explanation": "可以补充异常订单的处理边界。",
                "suggestion": "补充拦截或升级条件。",
            }
        ],
    }
    return json.dumps(payload, ensure_ascii=False)


def _result(raw: str, *, invocation_id: str = "inv_0001") -> AdvisorInvocation:
    return AdvisorInvocation(
        invocation_id=invocation_id,
        status="succeeded",
        output_text=raw,
        model="demo-model",
        usage={"model": "demo-model", "input_tokens": 42, "output_tokens": 18},
    )


def _make_runtime(
    tmp_path: Path, gateway: FakeGateway, *, entries: tuple[SnapshotEntry, ...] | None = None
):
    store = QualityStore(tmp_path / "quality.sqlite3")
    store.initialize()
    clock = FakeClock()
    ids = FakeIds()
    snapshots = FakeSnapshots(entries)
    service = InspectionService(store, clock, ids, snapshots, advisors=gateway)
    worker = QualityWorker(store, clock, ids, snapshots, advisors=gateway)
    return service, worker, store, clock


async def _drain(worker: QualityWorker) -> None:
    for _ in range(6):
        if await worker.run_once():
            return
    raise AssertionError("worker 未在限定推进次数内完成")


def _inspect(service: InspectionService, worker: QualityWorker) -> dict[str, Any]:
    inspection_id = service.submit(BODY)["inspection_id"]
    asyncio.run(_drain(worker))
    return service.get({"inspection_id": inspection_id})


def test_reviewed_text_success_is_durable_and_keeps_low_finding(tmp_path: Path) -> None:
    gateway = FakeGateway(result=_result(_reply()))
    service, worker, store, _clock = _make_runtime(tmp_path, gateway)
    view = _inspect(service, worker)

    assert view["status"] == "succeeded" and view["verdict"] == "pass"
    assert view["validity"] == "fresh" and view["revision"] == 6
    report = view["report"]
    assert report["reasons"] == []
    assert report["advisor"]["model_call_id"] == "inv_0001"
    assert report["advisor"]["model"] == "demo-model"
    assert report["advisor"]["usage"] == {
        "model": "demo-model",
        "input_tokens": 42,
        "output_tokens": 18,
    }
    assert report["advisor"]["summary"] == "流程表达清楚，可读性良好。"
    assert len(report["advisor"]["findings"]) == 1
    finding = report["advisor"]["findings"][0]
    assert finding["source"] == "model" and finding["severity"] == "low"
    assert finding["verbatim"] is True and finding["excerpt"] == "1. 核对订单。"
    assert "line" not in finding

    assert gateway.get_calls == 1
    request = gateway.requests[0]
    assert request.inspection_id == view["inspection_id"]
    assert request.client_request_key.startswith("quality-advisor-")
    assert len(request.client_request_key) == len("quality-advisor-") + 64
    assert request.purpose == "quality.skill.review.v1"
    assert request.system_prompt == RUBRIC
    assert request.response_schema == RESPONSE_SCHEMA
    assert request.max_output_tokens == 2000 and request.timeout_seconds == 120
    user = json.loads(request.user_content)
    assert user["policy"] == "reviewed_text.v1"
    assert [item["member"] for item in user["members"]] == [MEMBER]
    assert user["members"][0]["truncated"] is False
    assert "sk-test1234567890abcdef" not in request.user_content
    assert REDACTED in user["members"][0]["body"]
    assert RUBRIC_VERSION.startswith("ghrah-quality.rubric.")

    job = store.get_advisor_job(view["inspection_id"])
    assert job is not None and job["status"] == "succeeded"
    assert job["invocation_id"] == "inv_0001"
    assert job["submit_key"] == request.client_request_key
    assert job["attempts"] == 1
    assert "sk-test1234567890abcdef" not in str(job["request_json"])
    assert json.loads(str(job["output_json"]))["raw_text"] == _reply()


def test_high_model_finding_makes_report_inconclusive_not_reject(tmp_path: Path) -> None:
    gateway = FakeGateway(result=_result(_reply(severity="high")))
    service, worker, _store, _clock = _make_runtime(tmp_path, gateway)
    view = _inspect(service, worker)

    assert view["status"] == "succeeded"
    assert view["verdict"] == "inconclusive"
    report = view["report"]
    assert report["reasons"] == ["MODEL_HIGH_SEVERITY"]
    assert report["deterministic"]["errors"] == []
    assert report["advisor"]["status"] == "succeeded"
    assert report["advisor"]["findings"][0]["source"] == "model"
    assert report["advisor"]["findings"][0]["severity"] == "high"


def test_malformed_or_misplaced_model_reply_never_becomes_finding(tmp_path: Path) -> None:
    gateway = FakeGateway(
        result=_result(_reply(member="skills/not-submitted/SKILL.md", summary="RAW-MARKER"))
    )
    service, worker, _store, _clock = _make_runtime(tmp_path, gateway)
    view = _inspect(service, worker)

    assert view["status"] == "succeeded" and view["verdict"] == "inconclusive"
    report = view["report"]
    assert report["reasons"] == ["BAD_MODEL_OUTPUT"]
    advisor_report = report["advisor"]
    assert advisor_report["status"] == "failed"
    assert advisor_report["error_code"] == "BAD_MODEL_OUTPUT"
    assert advisor_report["model_call_id"] == "inv_0001" and advisor_report["model"] == "demo-model"
    assert advisor_report["usage"]["output_tokens"] == 18
    assert advisor_report["summary"] is None and advisor_report["findings"] == []
    assert "RAW-MARKER" not in json.dumps(report, ensure_ascii=False)


@pytest.mark.parametrize(
    ("provider_code", "stored_code"),
    [
        ("MODEL_UNAVAILABLE", "MODEL_UNAVAILABLE"),
        ("MODEL_TIMEOUT", "ADVISOR_TIMEOUT"),
        ("MODEL_CANCELLED", "MODEL_CANCELLED"),
        ("UNRECOGNIZED", "MODEL_FAILED"),
    ],
)
def test_provider_failures_produce_inconclusive_report(
    tmp_path: Path, provider_code: str, stored_code: str
) -> None:
    error = AdvisorExecutionError(
        provider_code,
        "平台未完成本次调用",
        model_call_id="inv_failed",
        model="demo-model",
        usage={"input_tokens": 3},
    )
    gateway = FakeGateway(submit_error=error)
    service, worker, _store, _clock = _make_runtime(tmp_path, gateway)
    view = _inspect(service, worker)

    assert view["status"] == "succeeded" and view["verdict"] == "inconclusive"
    report = view["report"]
    assert report["advisor"]["status"] == "failed"
    assert report["advisor"]["error_code"] == stored_code
    assert report["advisor"]["model_call_id"] == "inv_failed"
    assert report["advisor"]["model"] == "demo-model"
    assert report["advisor"]["usage"] == {"input_tokens": 3}
    assert report["advisor"]["findings"] == []
    assert report["reasons"] in (
        ["ADVISOR_FAILED"],
        ["ADVISOR_TIMEOUT"],
    )


def test_zero_timeout_does_not_submit_and_produces_inconclusive(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(REVIEWED_TEXT_V1.advisor, "timeout_seconds", 0)
    gateway = FakeGateway(result=_result(_reply()))
    service, worker, _store, _clock = _make_runtime(tmp_path, gateway)
    view = _inspect(service, worker)

    assert gateway.requests == []
    assert view["status"] == "succeeded" and view["verdict"] == "inconclusive"
    assert view["report"]["reasons"] == ["ADVISOR_TIMEOUT"]
    assert view["report"]["advisor"]["error_code"] == "ADVISOR_TIMEOUT"
    assert view["report"]["advisor"]["findings"] == []


def test_lost_submit_response_recovers_by_lookup_without_second_submit(tmp_path: Path) -> None:
    gateway = FakeGateway(result=_result(_reply()), lose_first_submit=True)
    service, worker, store, clock = _make_runtime(tmp_path, gateway)
    inspection_id = service.submit(BODY)["inspection_id"]

    assert asyncio.run(worker.run_once()) is False
    first = service.get({"inspection_id": inspection_id})
    assert first["status"] == "running" and first["stage"] == "advisor"
    job = store.get_advisor_job(inspection_id)
    assert job is not None and job["status"] == "pending_submit"
    assert job["invocation_id"] is None

    clock.advance(milliseconds=600)
    asyncio.run(_drain(worker))
    view = service.get({"inspection_id": inspection_id})
    assert view["status"] == "succeeded" and view["verdict"] == "pass"
    assert len(gateway.requests) == 1
    assert gateway.get_calls == 0
    saved = store.get_advisor_job(inspection_id)
    assert saved is not None and saved["status"] == "succeeded"


def test_pending_invocation_survives_next_worker_pass_and_reports_once(tmp_path: Path) -> None:
    gateway = FakeGateway()
    service, worker, store, clock = _make_runtime(tmp_path, gateway)
    inspection_id = service.submit(BODY)["inspection_id"]

    assert asyncio.run(worker.run_once()) is False
    pending = service.get({"inspection_id": inspection_id})
    assert pending["status"] == "running" and pending["stage"] == "advisor"
    job = store.get_advisor_job(inspection_id)
    assert job is not None and job["status"] == "submitted"
    assert job["invocation_id"] == "inv_0001"
    assert job["next_poll_at"] is not None
    assert gateway.get_calls == 0

    clock.advance(milliseconds=600)
    gateway.result = _result(_reply())
    assert asyncio.run(worker.run_once()) is True
    view = service.get({"inspection_id": inspection_id})
    assert view["status"] == "succeeded" and view["verdict"] == "pass"
    assert view["report"]["advisor"]["status"] == "succeeded"
    assert gateway.get_calls == 1
    assert len(gateway.requests) == 1
    assert asyncio.run(worker.run_once()) is False


def test_inspection_cancel_interrupts_pending_advisor_without_report(tmp_path: Path) -> None:
    gateway = FakeGateway()
    service, worker, store, _clock = _make_runtime(tmp_path, gateway)
    inspection_id = service.submit(BODY)["inspection_id"]
    assert asyncio.run(worker.run_once()) is False
    current = service.get({"inspection_id": inspection_id})
    assert current["status"] == "running" and current["stage"] == "advisor"
    assert current["advisor"] is not None

    cancelled = service.cancel(
        {
            "inspection_id": inspection_id,
            "expected_revision": current["revision"],
            "idempotency_key": "cancel_pending_advisor",
        }
    )
    assert cancelled["cancel_requested"] is True
    assert asyncio.run(worker.run_once()) is True
    view = service.get({"inspection_id": inspection_id})
    assert view["status"] == "cancelled" and view["report"] is None
    assert view["error"] is None and view["verdict"] is None
    assert gateway.cancelled == ["inv_0001"]
    job = store.get_advisor_job(inspection_id)
    assert job is not None and job["status"] == "cancelled"
    assert len(gateway.requests) == 1


def test_expired_invocation_cancels_and_reports_timeout(tmp_path: Path) -> None:
    gateway = FakeGateway()
    service, worker, store, clock = _make_runtime(tmp_path, gateway)
    inspection_id = service.submit(BODY)["inspection_id"]
    assert asyncio.run(worker.run_once()) is False
    clock.advance(seconds=121)

    assert asyncio.run(worker.run_once()) is True
    view = service.get({"inspection_id": inspection_id})
    assert view["status"] == "succeeded" and view["verdict"] == "inconclusive"
    assert view["report"]["advisor"]["error_code"] == "ADVISOR_TIMEOUT"
    assert view["report"]["reasons"] == ["ADVISOR_TIMEOUT"]
    assert gateway.cancelled == ["inv_0001"]
    job = store.get_advisor_job(inspection_id)
    assert job is not None and job["status"] == "failed"


def test_cancel_confirmation_accepts_late_success_but_never_revives_cancelled(
    tmp_path: Path,
) -> None:
    gateway = FakeGateway(late_result=_result(_reply()))
    service, worker, _store, clock = _make_runtime(tmp_path, gateway)
    inspection_id = service.submit(BODY)["inspection_id"]
    assert asyncio.run(worker.run_once()) is False
    clock.advance(seconds=121)

    assert asyncio.run(worker.run_once()) is True
    view = service.get({"inspection_id": inspection_id})
    assert view["status"] == "succeeded" and view["verdict"] == "pass"
    assert view["report"]["advisor"]["status"] == "succeeded"
    assert gateway.cancelled == ["inv_0001"]
    assert gateway.get_calls == 1


def test_budget_overflow_does_not_send_partial_members_and_is_inconclusive(tmp_path: Path) -> None:
    body = ("Follow the checklist carefully.\n" * 1000).encode()
    entries = tuple(
        SnapshotEntry(
            f"skills/{name}/SKILL.md",
            hashlib.sha256(
                f"---\nname: {name}\ndescription: {DESCRIPTION}\n---\n".encode() + body
            ).hexdigest(),
            f"---\nname: {name}\ndescription: {DESCRIPTION}\n---\n".encode() + body,
        )
        for name in ("aaa", "bbb")
    )
    gateway = FakeGateway(result=_result(_reply()))
    service, worker, store, _clock = _make_runtime(tmp_path, gateway, entries=entries)
    view = _inspect(service, worker)

    assert gateway.requests == []
    assert view["status"] == "succeeded" and view["verdict"] == "inconclusive"
    report = view["report"]
    assert report["advisor"]["status"] == "failed"
    assert report["advisor"]["error_code"] == "TEXT_BUDGET_EXCEEDED"
    assert report["advisor"]["findings"] == []
    assert report["deterministic"]["errors"] == []
    assert report["coverage"]["complete_for_scope"] is False
    assert report["coverage"]["evaluated_members"] == [
        "skills/aaa/SKILL.md",
        "skills/bbb/SKILL.md",
    ]
    assert report["reasons"] == [
        "INCOMPLETE_COVERAGE",
        "TEXT_BUDGET_EXCEEDED",
        "ADVISOR_FAILED",
    ]
    assert store.get_advisor_job(view["inspection_id"]) is None


def test_deterministic_reject_skips_model_and_keeps_reject(tmp_path: Path) -> None:
    raw = (
        b"---\nname: wrong-name\ndescription: Use for customer replies.\n---\n\n# Steps\n\nReply.\n"
    )
    entries = (SnapshotEntry(MEMBER, hashlib.sha256(raw).hexdigest(), raw),)
    gateway = FakeGateway(result=_result(_reply()))
    service, worker, store, _clock = _make_runtime(tmp_path, gateway, entries=entries)
    view = _inspect(service, worker)

    assert gateway.requests == []
    assert view["status"] == "succeeded" and view["verdict"] == "reject"
    report = view["report"]
    assert report["reasons"] == ["DETERMINISTIC_ERRORS"]
    assert report["advisor"]["status"] == "not_run_due_to_reject"
    assert report["advisor"]["model_call_id"] is None
    assert report["advisor"]["findings"] == []
    assert store.get_advisor_job(view["inspection_id"]) is None


def test_reviewed_inspection_without_gateway_fails_retryable_before_job(tmp_path: Path) -> None:
    gateway = FakeGateway()
    service, _worker, store, clock = _make_runtime(tmp_path, gateway)
    inspection_id = service.submit(BODY)["inspection_id"]
    worker = QualityWorker(store, clock, FakeIds(), FakeSnapshots(), advisors=None)

    assert asyncio.run(worker.run_once()) is True
    view = service.get({"inspection_id": inspection_id})
    assert view["status"] == "failed" and view["report"] is None and view["verdict"] is None
    assert view["error"]["code"] == "ADVISOR_UNAVAILABLE"
    assert view["error"]["retryable"] is True
    assert store.get_advisor_job(inspection_id) is None
    assert gateway.requests == []


def test_pending_advisor_fails_retryable_after_gateway_binding_is_lost(tmp_path: Path) -> None:
    gateway = FakeGateway()
    service, worker, store, clock = _make_runtime(tmp_path, gateway)
    inspection_id = service.submit(BODY)["inspection_id"]
    assert asyncio.run(worker.run_once()) is False
    pending = service.get({"inspection_id": inspection_id})
    assert pending["status"] == "running" and pending["stage"] == "advisor"

    restarted = QualityWorker(store, clock, FakeIds(), FakeSnapshots(), advisors=None)
    assert asyncio.run(restarted.run_once()) is True
    view = service.get({"inspection_id": inspection_id})
    assert view["status"] == "failed" and view["report"] is None and view["verdict"] is None
    assert view["error"] == {
        "code": "ADVISOR_UNAVAILABLE",
        "message": "受管模型执行端口未配置，无法完成文本顾问审阅",
        "retryable": True,
    }
    assert len(gateway.requests) == 1


def test_runtime_injects_same_gateway_into_service_and_worker(tmp_path: Path) -> None:
    gateway = FakeGateway(result=_result(_reply(severity="medium")))
    raw = SKILL
    snapshots = FakeSnapshots((SnapshotEntry(MEMBER, hashlib.sha256(raw).hexdigest(), raw),))
    kernel_worker = SimpleNamespace(
        endpoint=object(),
        enrollment="test-enrollment",
        caller=None,
        configuration={"quality_db": str(tmp_path / "runtime.sqlite3")},
    )
    clock = FakeClock()
    runtime = build_runtime(
        kernel_worker, snapshots=snapshots, clock=clock, ids=FakeIds(), advisors=gateway
    )

    async def exercise() -> dict[str, Any]:
        submitted = runtime.service.submit(BODY)
        assert submitted["status"] == "queued"
        assert await runtime.worker.run_once() is False
        clock.advance(seconds=2)
        assert await runtime.worker.run_once() is True
        return runtime.service.get({"inspection_id": submitted["inspection_id"]})

    view = asyncio.run(exercise())
    assert len(gateway.requests) == 1
    assert view["status"] == "succeeded" and view["verdict"] == "pass"
    assert view["report"]["advisor"]["status"] == "succeeded"
    assert view["report"]["advisor"]["findings"][0]["severity"] == "medium"
