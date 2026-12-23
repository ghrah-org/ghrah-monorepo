"""自进化运行时垂直切片：服务幂等/CAS、串行 Worker、门禁、人工评审与显式发布。"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from ghrah_evolution.domain.models import EvolutionError
from ghrah_evolution.service import EvolutionService
from ghrah_evolution.store.store import EvolutionStore
from ghrah_evolution.worker import EvolutionWorker, RuntimePorts
from support import (
    BASELINE_TEXT,
    MEMBER,
    FakeBaseline,
    FakeEvidence,
    FakePublisher,
    FakeQuality,
    FakeStager,
    FixedClock,
    FixedIds,
    evidence_items,
    submit_payload,
)


def make_runtime(
    tmp_path: Any,
    *,
    evidence: Any = None,
    baseline: Any = None,
    stager: Any = None,
    quality: Any = None,
    publisher: Any = None,
) -> tuple[EvolutionStore, EvolutionService, EvolutionWorker, FixedClock, RuntimePorts]:
    """装配共享 SQLite 的 store/service/worker 与 fake 端口。"""
    clock = FixedClock()
    store = EvolutionStore(tmp_path / "evolution.db", clock=clock.now)
    service = EvolutionService(store, ids=FixedIds("svc"), clock=clock)
    ports = RuntimePorts(
        evidence=evidence or FakeEvidence(evidence_items()),
        baseline=baseline or FakeBaseline(),
        stager=stager or FakeStager(),
        quality=quality or FakeQuality(),
        publisher=publisher or FakePublisher(),
    )
    worker = EvolutionWorker(store, ports=ports, ids=FixedIds("wrk"), clock=clock)
    return store, service, worker, clock, ports


def expect_code(code: str, call: Any) -> EvolutionError:
    """断言调用抛出指定稳定错误码并返回异常。"""
    with pytest.raises(EvolutionError) as captured:
        call()
    assert captured.value.code == code
    return captured.value


def drive(worker: EvolutionWorker) -> int:
    """同步驱动 Worker 排空当前可做工作。"""
    return asyncio.run(worker.drain())


def approved_candidate(
    tmp_path: Any, *, publisher: Any = None
) -> tuple[Any, Any, Any, Any, dict[str, Any], dict[str, Any]]:
    """推进到人工批准完成，返回 store/service/worker/ports/候选视图/评审响应。"""
    store, service, worker, clock, ports = make_runtime(tmp_path, publisher=publisher)
    submitted = service.dispatch("run_submit", submit_payload())
    drive(worker)
    candidate = service.dispatch(
        "candidate_get", {"candidate_id": submitted["run"]["candidates"][0]["candidate_id"]}
    )
    assert candidate["gate"]["eligible"] is True
    review = service.dispatch(
        "candidate_approve",
        {
            "candidate_id": candidate["candidate_id"],
            "expected_revision": candidate["revision"],
            "expected_gate_digest": candidate["gate"]["digest"],
            "idempotency_key": "approve-key-0001",
            "note": "人工核对后批准",
        },
        principal="reviewer-1",
    )
    refreshed = service.dispatch("candidate_get", {"candidate_id": candidate["candidate_id"]})
    return store, service, worker, ports, refreshed, review


def test_happy_path_requires_human_approval_before_publish(tmp_path: Any) -> None:
    """完整切片：queued→脱敏证据→units→候选→暂存→质检门禁→人工批准→发布。"""
    _, service, worker, _, ports = make_runtime(tmp_path)
    submitted = service.dispatch("run_submit", submit_payload())
    run_id = submitted["run_id"]
    assert submitted["created"] is True and submitted["status"] == "queued"
    replay = service.dispatch("run_submit", submit_payload())
    assert replay["run_id"] == run_id and replay["created"] is False
    expect_code(
        "IDEMPOTENCY_CONFLICT",
        lambda: service.dispatch("run_submit", submit_payload(policy_id="assisted.v1")),
    )
    listed = service.dispatch("run_list", {"limit": 10})
    assert [item["run_id"] for item in listed["items"]] == [run_id]
    assert "deterministic.v1" in [
        item["id"] for item in service.dispatch("policy_list", {})["items"]
    ]

    steps = drive(worker)
    assert steps >= 1
    assert asyncio.run(worker.run_once()) is False
    run = service.dispatch("run_get", {"run_id": run_id})
    assert run["status"] == "completed"
    assert run["cancel_requested"] is False and run["error"] is None
    assert run["evidence"]["item_count"] == 2
    assert run["evidence"]["redactions"]
    assert len(run["units"]) == 1 and run["units"][0]["kind"] == "user_correction"
    assert run["generation"]["used"] == "deterministic.v1"
    summary = run["candidates"][0]
    assert summary["stage"] == "awaiting_review"
    assert summary["eligible"] is True and summary["review"] == "pending"

    candidate_id = summary["candidate_id"]
    candidate = service.dispatch("candidate_get", {"candidate_id": candidate_id})
    assert candidate["stage"]["state"] == "awaiting_review"
    assert candidate["stage"]["execution_state"] == "staged"
    assert candidate["stage"]["invalid_reason"] is None
    assert candidate["stage"]["core_candidate_id"] == "core-candidate-1"
    assert candidate["stage"]["changed_paths"] == [MEMBER]
    assert candidate["diff"]["format"] == "unified"
    assert "ghrah:evolution:guidance:v1" in candidate["diff"]["text"]
    assert candidate["diff"]["new_sha256"] == candidate["patched_sha256"]
    assert candidate["assessment"]["status"] == "passed"
    assert candidate["assessment"]["verdict"] == "pass"
    assert candidate["assessment"]["fresh"] is True
    gate = candidate["gate"]
    assert gate["eligible"] is True and gate["reasons"] == []
    assert gate["human_approval_required"] is True
    assert gate["automatic_publication_allowed"] is False
    checks = {item["code"]: item for item in gate["checks"]}
    assert checks["patch_local"]["status"] == "pass"
    assert checks["core_staged"]["status"] == "pass"
    assert checks["quality_pass"]["status"] == "pass"
    assert checks["report_fresh"]["status"] == "pass"
    assert checks["behavior"]["status"] == "not_run"
    assert checks["human_approval"]["status"] == "fail"
    assert checks["human_approval"]["reason_code"] == "REVIEW_REQUIRED"
    assert candidate["diagnosis_evidence"][0]["seq"] == 2
    assert "sk-abcdefghijklmnopqrstuvwx" not in candidate["diagnosis_evidence"][0]["text"]
    stager_request = ports.stager.requests[0]
    assert stager_request.baseline_digest == candidate["baseline"]["digest"]
    assert stager_request.original == BASELINE_TEXT
    assert stager_request.original != stager_request.patched
    assert len(stager_request.patched) > len(stager_request.original)
    assert b"ghrah:evolution:guidance:v1" in stager_request.patched
    assert stager_request.patched_sha256 == candidate["patched_sha256"]
    assert len(ports.quality.submits) == 1

    revision = candidate["revision"]
    publish_base = {
        "candidate_id": candidate_id,
        "expected_revision": revision,
        "gate_digest": gate["digest"],
        "review_id": "not-yet",
        "idempotency_key": "publish-key-0001",
    }
    expect_code(
        "REVIEW_REQUIRED",
        lambda: service.dispatch("candidate_publish", publish_base, principal="reviewer-1"),
    )
    assert ports.publisher.calls == []

    expect_code(
        "GATE_CHANGED",
        lambda: service.dispatch(
            "candidate_approve",
            {
                "candidate_id": candidate_id,
                "expected_revision": revision,
                "expected_gate_digest": "sha256:" + "0" * 64,
                "idempotency_key": "approve-bad-gate",
            },
            principal="reviewer-1",
        ),
    )
    expect_code(
        "REVISION_CONFLICT",
        lambda: service.dispatch(
            "candidate_approve",
            {
                "candidate_id": candidate_id,
                "expected_revision": revision + 5,
                "expected_gate_digest": gate["digest"],
                "idempotency_key": "approve-bad-rev",
            },
            principal="reviewer-1",
        ),
    )
    approve_payload = {
        "candidate_id": candidate_id,
        "expected_revision": revision,
        "expected_gate_digest": gate["digest"],
        "idempotency_key": "approve-key-0001",
        "note": "人工核对后批准",
    }
    review = service.dispatch("candidate_approve", approve_payload, principal="reviewer-1")
    assert review["decision"] == "approved" and review["revision"] == revision + 1
    assert review["candidate"]["review"]["reviewer"] == "reviewer-1"
    assert review["candidate"]["gate"]["eligible"] is True
    human = [c for c in review["candidate"]["gate"]["checks"] if c["code"] == "human_approval"][0]
    assert human["status"] == "pass"
    replay_review = service.dispatch("candidate_approve", approve_payload, principal="reviewer-1")
    assert replay_review == review
    expect_code(
        "IDEMPOTENCY_CONFLICT",
        lambda: service.dispatch(
            "candidate_approve", {**approve_payload, "note": "不同请求"}, principal="reviewer-1"
        ),
    )
    expect_code(
        "REVIEW_EXISTS",
        lambda: service.dispatch(
            "candidate_approve",
            {
                **approve_payload,
                "expected_revision": review["revision"],
                "idempotency_key": "approve-key-0002",
            },
            principal="reviewer-1",
        ),
    )

    revised = revision + 1
    expect_code(
        "REVIEW_MISMATCH",
        lambda: service.dispatch(
            "candidate_publish",
            {**publish_base, "expected_revision": revised, "review_id": "wrong-review"},
        ),
    )
    published = service.dispatch(
        "candidate_publish",
        {**publish_base, "expected_revision": revised, "review_id": review["review_id"]},
        principal="reviewer-1",
    )
    assert published["status"] == "queued" and published["revision"] == revised + 1
    assert ports.publisher.calls == []
    replay_publish = service.dispatch(
        "candidate_publish",
        {
            **publish_base,
            "expected_revision": revised,
            "review_id": review["review_id"],
            "idempotency_key": "publish-key-0001",
        },
    )
    assert replay_publish == published
    expect_code(
        "PUBLICATION_EXISTS",
        lambda: service.dispatch(
            "candidate_publish",
            {
                **publish_base,
                "expected_revision": published["revision"],
                "review_id": review["review_id"],
                "idempotency_key": "publish-key-0002",
            },
        ),
    )
    queued_view = service.dispatch("candidate_get", {"candidate_id": candidate_id})
    assert queued_view["publication"]["status"] == "queued"
    assert queued_view["diff"] == candidate["diff"]
    assert drive(worker) >= 1
    assert len(ports.publisher.calls) == 1
    call = ports.publisher.calls[0]
    assert call == {
        "candidate_id": "core-candidate-1",
        "expected_digest": candidate["stage"]["core_candidate_digest"],
        "idempotency_key": "evolution:core-candidate-1",
    }
    done = service.dispatch("candidate_get", {"candidate_id": candidate_id})
    assert done["publication"]["status"] == "published"
    assert done["publication"]["version"] == {
        "version_id": "ability-version-002",
        "version_label": "v2",
    }
    final_run = service.dispatch("run_get", {"run_id": run_id})
    assert final_run["candidates"][0]["stage"] == "published"
    assert final_run["status"] == "completed"
    assert len(ports.publisher.calls) == 1


def test_assisted_policy_reports_fallback_without_claiming_model(tmp_path: Any) -> None:
    """assisted.v1 在模型端口未接时使用确定性生成并显式记录降级原因。"""
    _, service, worker, _, _ = make_runtime(tmp_path)
    submitted = service.dispatch("run_submit", submit_payload("submit-assisted-01", "assisted.v1"))
    drive(worker)
    run = service.dispatch("run_get", {"run_id": submitted["run_id"]})
    assert run["generation"]["requested"] == "assisted.v1"
    assert run["generation"]["used"] == "deterministic.v1"
    assert run["generation"]["degraded_reason"] == "MODEL_UNAVAILABLE"
    assert run["generation"]["model_call_id"] is None
    assert "MODEL_UNAVAILABLE_FALLBACK" in run["error_codes"]
    assert run["candidates"] and run["candidates"][0]["eligible"] is True


def test_cancel_queued_is_immediate_idempotent_and_blocks_worker(tmp_path: Any) -> None:
    """queued 取消立即终态；重放幂等，新键或错修订明确失败，Worker 不再领取。"""
    _, service, worker, _, ports = make_runtime(tmp_path)
    submitted = service.dispatch("run_submit", submit_payload())
    run_id = submitted["run_id"]
    expect_code(
        "REVISION_CONFLICT",
        lambda: service.dispatch(
            "run_cancel",
            {"run_id": run_id, "expected_revision": 9, "idempotency_key": "cancel-wrong-rev"},
        ),
    )
    cancel_payload = {
        "run_id": run_id,
        "expected_revision": 1,
        "idempotency_key": "cancel-queued-01",
    }
    cancelled = service.dispatch("run_cancel", cancel_payload)
    assert cancelled["status"] == "cancelled" and cancelled["cancel_requested"] is True
    assert cancelled["revision"] == 2 and cancelled["finished_at"] is not None
    assert service.dispatch("run_cancel", cancel_payload)["status"] == "cancelled"
    expect_code(
        "ALREADY_TERMINAL",
        lambda: service.dispatch(
            "run_cancel",
            {"run_id": run_id, "expected_revision": 2, "idempotency_key": "cancel-queued-02"},
        ),
    )
    expect_code(
        "IDEMPOTENCY_CONFLICT",
        lambda: service.dispatch(
            "run_cancel",
            {"run_id": run_id, "expected_revision": 2, "idempotency_key": "cancel-queued-01"},
        ),
    )
    expect_code("RUN_NOT_FOUND", lambda: service.dispatch("run_get", {"run_id": "missing-run"}))
    assert asyncio.run(worker.run_once()) is False
    assert ports.evidence.calls == []
    assert service.dispatch("run_get", {"run_id": run_id})["status"] == "cancelled"


def test_running_cancel_is_cooperative_and_stops_before_later_stages(tmp_path: Any) -> None:
    """执行中的取消只在阶段边界生效，不保存证据、不生成候选。"""
    holder: dict[str, Any] = {}

    def request_cancel() -> None:
        store: EvolutionStore = holder["store"]
        current = store.get_run(holder["run_id"])
        store.cancel_run(
            run_id=holder["run_id"],
            expected_revision=current["revision"],
            idempotency_key="cancel-running-01",
        )

    evidence = FakeEvidence(evidence_items(), on_read=request_cancel)
    store, service, worker, _, ports = make_runtime(tmp_path, evidence=evidence)
    submitted = service.dispatch("run_submit", submit_payload())
    holder.update(store=store, run_id=submitted["run_id"])
    assert submitted["status"] == "queued"
    drive(worker)
    run = service.dispatch("run_get", {"run_id": holder["run_id"]})
    assert run["status"] == "cancelled"
    assert run["cancel_requested"] is True
    assert run["error"] is None
    assert run["candidates"] == []
    assert run["evidence"]["status"] == "pending"
    assert run["finished_at"] is not None
    assert len(evidence.calls) == 1
    assert ports.baseline.calls == [] and ports.stager.requests == []
    assert asyncio.run(worker.run_once()) is False


def test_running_cancel_after_claim_is_idempotent_and_second_cancel_rejected(tmp_path: Any) -> None:
    """已领取运行的新幂等键取消返回 ALREADY_TERMINAL，重放旧键仍返回相同视图。"""
    store, service, worker, _, ports = make_runtime(tmp_path)
    submitted = service.dispatch("run_submit", submit_payload())
    run_id = submitted["run_id"]
    claimed = store.claim_run()
    assert claimed is not None and claimed["status"] == "running" and claimed["revision"] == 2
    payload = {"run_id": run_id, "expected_revision": 2, "idempotency_key": "cancel-active-001"}
    view = service.dispatch("run_cancel", payload)
    assert view["status"] == "running" and view["cancel_requested"] is True
    assert view["stage"] == "cancelling" and view["finished_at"] is None
    assert service.dispatch("run_cancel", payload) == view
    assert drive(worker) >= 1
    final = service.dispatch("run_get", {"run_id": run_id})
    assert final["status"] == "cancelled" and final["finished_at"] is not None
    assert ports.evidence.calls == []
    expect_code(
        "ALREADY_TERMINAL",
        lambda: service.dispatch(
            "run_cancel",
            {"run_id": run_id, "expected_revision": 2, "idempotency_key": "cancel-active-002"},
        ),
    )


def test_reject_blocks_publish_and_is_idempotent(tmp_path: Any) -> None:
    """人工拒绝后不能发布，拒绝本身幂等且记录 reviewer。"""
    _, service, worker, _, ports = make_runtime(tmp_path)
    submitted = service.dispatch("run_submit", submit_payload())
    drive(worker)
    run_view = service.dispatch("run_get", {"run_id": submitted["run_id"]})
    candidate_id = run_view["candidates"][0]["candidate_id"]
    candidate = service.dispatch("candidate_get", {"candidate_id": candidate_id})
    reject_payload = {
        "candidate_id": candidate_id,
        "expected_revision": candidate["revision"],
        "expected_gate_digest": candidate["gate"]["digest"],
        "idempotency_key": "reject-key-0001",
        "note": "不建议修改",
    }
    rejected = service.dispatch("candidate_reject", reject_payload, principal="reviewer-2")
    assert rejected["decision"] == "rejected"
    view = rejected["candidate"]
    assert view["review"]["decision"] == "rejected" and view["review"]["reviewer"] == "reviewer-2"
    human = [c for c in view["gate"]["checks"] if c["code"] == "human_approval"][0]
    assert human["status"] == "fail" and human["reason_code"] == "REVIEW_REJECTED"
    assert service.dispatch("candidate_reject", reject_payload, principal="reviewer-2") == rejected
    expect_code(
        "REVIEW_REQUIRED",
        lambda: service.dispatch(
            "candidate_publish",
            {
                "candidate_id": candidate_id,
                "expected_revision": view["revision"],
                "gate_digest": view["gate"]["digest"],
                "review_id": rejected["review_id"],
                "idempotency_key": "publish-after-reject",
            },
        ),
    )
    assert drive(worker) == 0
    assert ports.publisher.calls == []
    summary = service.dispatch("run_get", {"run_id": submitted["run_id"]})["candidates"][0]
    assert summary["stage"] == "review_rejected" and summary["review"] == "rejected"
    assert summary["publication"] == "not_requested"
    expect_code(
        "REVIEW_EXISTS",
        lambda: service.dispatch(
            "candidate_approve",
            {
                "candidate_id": candidate_id,
                "expected_revision": view["revision"],
                "expected_gate_digest": view["gate"]["digest"],
                "idempotency_key": "approve-after-reject",
                "note": None,
            },
            principal="reviewer-2",
        ),
    )
