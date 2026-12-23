"""运行时测试装配：共享 SQLite 的 fake store/service/worker 与断言辅助。"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from ghrah_evolution.domain.models import EvolutionError
from ghrah_evolution.service import EvolutionService
from ghrah_evolution.store.store import EvolutionStore
from ghrah_evolution.worker import EvolutionWorker, RuntimePorts
from support import (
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
    model: Any = None,
) -> tuple[EvolutionStore, EvolutionService, EvolutionWorker, FixedClock, RuntimePorts]:
    """装配共享 SQLite 的 store/service/worker 与 fake 端口；显式传入的对象即使为假值也保留。"""
    clock = FixedClock()
    store = EvolutionStore(tmp_path / "evolution.db", clock=clock.now)
    service = EvolutionService(store, ids=FixedIds("svc"), clock=clock)
    ports = RuntimePorts(
        evidence=FakeEvidence(evidence_items()) if evidence is None else evidence,
        baseline=FakeBaseline() if baseline is None else baseline,
        stager=FakeStager() if stager is None else stager,
        quality=FakeQuality() if quality is None else quality,
        publisher=FakePublisher() if publisher is None else publisher,
        model=model if model is not None else RuntimePorts().model,
    )
    worker = EvolutionWorker(store, ports=ports, ids=FixedIds("wrk"), clock=clock)
    return store, service, worker, clock, ports


def expect_code(code: str, call: Any) -> EvolutionError:
    """断言调用抛出指定稳定错误码并返回异常。"""
    with pytest.raises(EvolutionError) as captured:
        call()
    assert captured.value.code == code, captured.value.code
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
    run = service.dispatch("run_get", {"run_id": submitted["run_id"]})
    candidate = service.dispatch(
        "candidate_get", {"candidate_id": run["candidates"][0]["candidate_id"]}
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
