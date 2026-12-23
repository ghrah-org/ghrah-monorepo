"""运行时失败路径：无效候选、未接端口、质检拒绝/过期、重新评估与发布失败。"""

from __future__ import annotations

import asyncio
from typing import Any

from ghrah_evolution.ports import (
    PortUnavailable,
    UnavailableCandidatePublisher,
    UnavailableCandidateStager,
    UnavailableQualityChecker,
    Uuid7Store,
)
from ghrah_evolution.worker import EvolutionWorker, RuntimePorts
from harness import approved_candidate, drive, expect_code, make_runtime
from support import FakeBaseline, FakeQuality, submit_payload


def _submitted(tmp_path: Any, **kwargs: Any) -> tuple[Any, Any, Any, Any, Any, str, dict[str, Any]]:
    """提交一次运行并排空 worker，返回装配对象、运行 ID 与候选视图。"""
    store, service, worker, clock, ports = make_runtime(tmp_path, **kwargs)
    submitted = service.dispatch("run_submit", submit_payload())
    run_id = submitted["run_id"]
    drive(worker)
    run = service.dispatch("run_get", {"run_id": run_id})
    assert run["candidates"], run
    candidate = service.dispatch(
        "candidate_get", {"candidate_id": run["candidates"][0]["candidate_id"]}
    )
    return store, service, worker, clock, ports, run_id, candidate


def test_invalid_baseline_marks_candidate_invalid_without_staging(tmp_path: Any) -> None:
    """基线文本物化失败时记录 invalid_reason 与真实错误码，不调用暂存或质检。"""
    store, service, worker, clock, ports, run_id, candidate = _submitted(
        tmp_path, baseline=FakeBaseline(text=b"not a valid skill document\n")
    )
    run = service.dispatch("run_get", {"run_id": run_id})
    assert run["status"] == "completed"
    assert candidate["stage"]["state"] == "blocked"
    assert candidate["stage"]["execution_state"] == "invalid"
    assert candidate["stage"]["invalid_reason"]
    assert candidate["stage"]["error_code"] == candidate["stage"]["invalid_reason"]
    assert candidate["diff"] is None and candidate["patched_sha256"] is None
    assert candidate["stage"]["core_candidate_id"] is None
    assert candidate["assessment"] is None and candidate["gate"] is None
    assert ports.stager.requests == [] and ports.quality.submits == []
    summary = run["candidates"][0]
    assert summary["stage"] == "blocked" and summary["eligible"] is False
    expect_code(
        "CANDIDATE_INVALID",
        lambda: service.dispatch(
            "candidate_approve",
            {
                "candidate_id": candidate["candidate_id"],
                "expected_revision": candidate["revision"],
                "expected_gate_digest": "sha256:" + "0" * 64,
                "idempotency_key": "approve-invalid-0001",
            },
            principal="reviewer-1",
        ),
    )
    expect_code(
        "NOT_ELIGIBLE",
        lambda: service.dispatch(
            "candidate_publish",
            {
                "candidate_id": candidate["candidate_id"],
                "expected_revision": candidate["revision"],
                "gate_digest": "sha256:" + "0" * 64,
                "review_id": "review-x",
                "idempotency_key": "publish-invalid-0001",
            },
        ),
    )
    assert asyncio.run(worker.run_once()) is False


def test_unavailable_staging_port_marks_stage_failed_and_keeps_diff(tmp_path: Any) -> None:
    """Core staging 未接时候选保持 diff 并显式失败，不伪造已暂存或门禁。"""
    _store, service, worker, _clock, ports, run_id, candidate = _submitted(
        tmp_path, stager=UnavailableCandidateStager()
    )
    run = service.dispatch("run_get", {"run_id": run_id})
    assert run["status"] == "completed" and run["error"] is None
    assert candidate["diff"] is not None and candidate["diff"]["format"] == "unified"
    assert (
        candidate["patched_sha256"]
        and candidate["diff"]["new_sha256"] == candidate["patched_sha256"]
    )
    assert candidate["stage"]["state"] == "blocked"
    assert candidate["stage"]["execution_state"] == "stage_failed"
    assert candidate["stage"]["error_code"] == "DEPENDENCY_UNAVAILABLE"
    assert candidate["stage"]["error"]["retryable"] is True
    assert candidate["stage"]["core_candidate_id"] is None
    assert candidate["assessment"] is None and candidate["gate"] is None
    assert candidate["publication"]["status"] == "not_requested"
    assert ports.quality.submits == []
    summary = run["candidates"][0]
    assert summary["stage"] == "blocked" and summary["eligible"] is False
    expect_code(
        "CANDIDATE_INVALID",
        lambda: service.dispatch(
            "candidate_approve",
            {
                "candidate_id": candidate["candidate_id"],
                "expected_revision": candidate["revision"],
                "expected_gate_digest": "sha256:" + "0" * 64,
                "idempotency_key": "approve-unstaged-0001",
            },
            principal="reviewer-1",
        ),
    )
    assert asyncio.run(worker.run_once()) is False


def test_default_ports_fail_run_explicitly_at_evidence(tmp_path: Any) -> None:
    """生产默认端口全部不可用时，运行在证据阶段失败并给出稳定错误码。"""
    store, service, _worker, clock, _ports = make_runtime(tmp_path)
    default_worker = EvolutionWorker(store, ports=RuntimePorts(), ids=Uuid7Store(), clock=clock)
    submitted = service.dispatch("run_submit", submit_payload())
    assert drive(default_worker) == 1
    run = service.dispatch("run_get", {"run_id": submitted["run_id"]})
    assert run["status"] == "failed" and run["stage"] == "evidence"
    assert run["error"]["code"] == "DEPENDENCY_UNAVAILABLE"
    assert run["error"]["retryable"] is True
    assert run["error"]["code"] in run["error_codes"]
    assert run["candidates"] == [] and run["evidence"]["status"] == "pending"
    assert run["finished_at"] is not None
    assert asyncio.run(default_worker.run_once()) is False


def test_baseline_port_unavailable_marks_stage_failed(tmp_path: Any) -> None:
    """读取 Ability 基线端口不可用时，候选记录显式 stage_failed。"""

    class UnavailableBaseline(FakeBaseline):
        """模拟 Core Ability 基线端口未接。"""

        async def read_baseline(self, *, version_id: str, digest: str, member: str) -> Any:
            """始终抛出端口不可用。"""
            del version_id, digest, member
            raise PortUnavailable("DEPENDENCY_UNAVAILABLE", "Core Ability 基线端口不可用")

    _store, _service, _worker, clock, ports, _run_id, candidate = _submitted(
        tmp_path, baseline=UnavailableBaseline()
    )
    assert candidate["stage"]["state"] == "blocked"
    assert candidate["stage"]["execution_state"] == "stage_failed"
    assert candidate["stage"]["error_code"] == "DEPENDENCY_UNAVAILABLE"
    assert candidate["stage"]["error"]["retryable"] is True
    assert candidate["diff"] is None and candidate["assessment"] is None
    assert ports.stager.requests == []


def test_unavailable_quality_marks_assessment_failed_and_blocks_approval(tmp_path: Any) -> None:
    """Quality 端口未接时评估失败、门禁不可通过，人工批准返回 NOT_ELIGIBLE。"""
    _store, service, worker, _clock, ports, run_id, candidate = _submitted(
        tmp_path, quality=UnavailableQualityChecker()
    )
    assert isinstance(ports.quality, UnavailableQualityChecker)
    assert candidate["stage"]["state"] == "blocked"
    assert candidate["stage"]["execution_state"] == "staged"
    assert candidate["assessment"]["status"] == "failed"
    assert candidate["assessment"]["error_code"] == "QUALITY_UNAVAILABLE"
    assert candidate["assessment"]["fresh"] is False
    gate = candidate["gate"]
    assert gate is not None and gate["eligible"] is False
    assert "QUALITY_UNAVAILABLE" in gate["reasons"]
    assert gate["behavior"] == "require_human_approval" or gate["eligible"] is False
    run = service.dispatch("run_get", {"run_id": run_id})
    assert run["candidates"][0]["stage"] == "blocked"
    assert run["candidates"][0]["eligible"] is False
    expect_code(
        "NOT_ELIGIBLE",
        lambda: service.dispatch(
            "candidate_approve",
            {
                "candidate_id": candidate["candidate_id"],
                "expected_revision": candidate["revision"],
                "expected_gate_digest": gate["digest"],
                "idempotency_key": "approve-unavailable-quality",
            },
            principal="reviewer-1",
        ),
    )
    expect_code(
        "NOT_ELIGIBLE",
        lambda: service.dispatch(
            "candidate_publish",
            {
                "candidate_id": candidate["candidate_id"],
                "expected_revision": candidate["revision"],
                "gate_digest": gate["digest"],
                "review_id": "review-x",
                "idempotency_key": "publish-unavailable-quality",
            },
        ),
    )
    assert asyncio.run(worker.run_once()) is False


def test_quality_reject_verdict_blocks_approval(tmp_path: Any) -> None:
    """Quality 报告 verdict=reject 时门禁含 QUALITY_REJECTED 且不可批准。"""
    _store, service, worker, _clock, _ports, _run_id, candidate = _submitted(
        tmp_path, quality=FakeQuality(verdict="reject")
    )
    assert candidate["assessment"]["status"] == "passed"
    assert candidate["assessment"]["verdict"] == "reject"
    assert candidate["assessment"]["fresh"] is True
    gate = candidate["gate"]
    assert gate["eligible"] is False and "QUALITY_REJECTED" in gate["reasons"]
    expect_code(
        "NOT_ELIGIBLE",
        lambda: service.dispatch(
            "candidate_approve",
            {
                "candidate_id": candidate["candidate_id"],
                "expected_revision": candidate["revision"],
                "expected_gate_digest": gate["digest"],
                "idempotency_key": "approve-rejected-quality",
            },
            principal="reviewer-1",
        ),
    )
    assert asyncio.run(worker.run_once()) is False


def test_expired_report_requires_reassess_before_approval(tmp_path: Any) -> None:
    """报告过期后批准被拒绝；重新发起评估产生新门禁后才可人工批准。"""
    quality = FakeQuality()
    store, service, worker, clock, ports, run_id, candidate = _submitted(tmp_path, quality=quality)
    original_gate = candidate["gate"]
    assert original_gate["eligible"] is True
    candidate_id = candidate["candidate_id"]

    clock.advance(hours=2)
    expired = service.dispatch("candidate_get", {"candidate_id": candidate_id})
    assert expired["assessment"]["fresh"] is False
    assert expired["gate"]["eligible"] is False
    assert "QUALITY_REPORT_EXPIRED" in expired["gate"]["reasons"]
    assert expired["gate"]["digest"] != original_gate["digest"]
    expect_code(
        "GATE_CHANGED",
        lambda: service.dispatch(
            "candidate_approve",
            {
                "candidate_id": candidate_id,
                "expected_revision": expired["revision"],
                "expected_gate_digest": original_gate["digest"],
                "idempotency_key": "approve-expired-stale-gate",
            },
            principal="reviewer-1",
        ),
    )
    # 过期后即使使用刚重算出的门禁摘要，持久门禁事实已变化也必须拒绝批准。
    expect_code(
        "GATE_CHANGED",
        lambda: service.dispatch(
            "candidate_approve",
            {
                "candidate_id": candidate_id,
                "expected_revision": expired["revision"],
                "expected_gate_digest": expired["gate"]["digest"],
                "idempotency_key": "approve-expired-fresh-gate",
            },
            principal="reviewer-1",
        ),
    )
    # 新的 Quality 报告覆盖当前时间窗，过期旧报告保留审计。
    quality.created_at = "2026-01-01T13:59:00Z"
    quality.expires_at = "2026-01-01T15:00:00Z"
    reassess_payload = {
        "candidate_id": candidate_id,
        "expected_revision": expired["revision"],
        "idempotency_key": "reassess-expired-0001",
    }
    reassessed = service.dispatch("candidate_reassess", reassess_payload)
    assert reassessed["revision"] == expired["revision"] + 1
    assert reassessed["assessment"]["status"] in ("submitting", "pending")
    assert len(reassessed["assessments_history"]) == 2
    assert reassessed["assessments_history"][0]["status"] == "passed"
    assert service.dispatch("candidate_reassess", reassess_payload) == reassessed

    assert drive(worker) >= 1
    refreshed = service.dispatch("candidate_get", {"candidate_id": candidate_id})
    assert refreshed["assessment"]["fresh"] is True
    assert refreshed["assessment"]["verdict"] == "pass"
    assert refreshed["gate"]["eligible"] is True
    assert refreshed["gate"]["digest"] != expired["gate"]["digest"]
    assert len(refreshed["assessments_history"]) == 2
    assert len(quality.submits) == 2
    approved = service.dispatch(
        "candidate_approve",
        {
            "candidate_id": candidate_id,
            "expected_revision": refreshed["revision"],
            "expected_gate_digest": refreshed["gate"]["digest"],
            "idempotency_key": "approve-reassessed-0001",
        },
        principal="reviewer-1",
    )
    assert approved["decision"] == "approved"
    assert approved["candidate"]["gate"]["eligible"] is True
    assert approved["candidate"]["review"]["gate_digest"] == refreshed["gate"]["digest"]
    assert asyncio.run(worker.run_once()) is False


def test_publish_port_unavailable_reports_failed_publication_without_version(tmp_path: Any) -> None:
    """人工批准后发布请求可以入队；Core promote 未接时显式失败且不产生伪造版本。"""
    _store, service, worker, _ports, candidate, _review = approved_candidate(
        tmp_path, publisher=UnavailableCandidatePublisher()
    )
    candidate_id = candidate["candidate_id"]
    request = service.dispatch(
        "candidate_publish",
        {
            "candidate_id": candidate_id,
            "expected_revision": candidate["revision"],
            "gate_digest": candidate["gate"]["digest"],
            "review_id": candidate["review"]["id"],
            "idempotency_key": "publish-unavailable-0001",
        },
    )
    assert request["status"] == "queued"
    assert request["revision"] == candidate["revision"] + 1
    assert drive(worker) >= 1
    failed = service.dispatch("candidate_get", {"candidate_id": candidate_id})
    publication = failed["publication"]
    assert publication["status"] == "failed"
    assert publication["version"] is None
    assert publication["error"]["code"] == "DEPENDENCY_UNAVAILABLE"
    assert publication["error"]["retryable"] is True
    assert failed["review"]["decision"] == "approved"
    assert failed["gate"]["eligible"] is True
    assert failed["stage"]["state"] == "approved"
    assert failed["stage"]["execution_state"] == "staged"
    run = service.dispatch("run_get", {"run_id": failed["run_id"]})
    assert run["status"] == "completed"
    assert run["candidates"][0]["publication"] == "failed"
    assert asyncio.run(worker.run_once()) is False


def test_quality_port_receives_only_declared_subject(tmp_path: Any) -> None:
    """提交给 Quality 的 subject 只包含候选与基线身份，不泄漏原始证据文本。"""
    _store, _service, _worker, _clock, ports, _run_id, candidate = _submitted(tmp_path)
    assert len(ports.quality.submits) == 1
    submit = ports.quality.submits[0]
    assert submit["submit_key"].startswith("sha256:") and len(submit["submit_key"]) == 71
    assert submit["policy_id"] == "structure.v1"
    assert submit["subject"]["kind"] == "ability_candidate"
    assert submit["subject"]["id"] == "core-candidate-1"
    assert submit["subject"]["digest"].startswith("sha256:")
    assert "sk-abcdefghijklmnopqrstuvwx" not in str(submit)
    assert isinstance(ports.quality, FakeQuality) and isinstance(ports.quality.gets[0], str)
