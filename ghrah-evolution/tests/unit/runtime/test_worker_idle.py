"""Worker 等待外部轮询时的空闲语义，避免常驻循环忙转。"""

from __future__ import annotations

import asyncio
from typing import Any

from ghrah_evolution.ports import ModelReceipt, ModelResult, QualityInspection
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


class IdleModel:
    """返回受理回执并在后续轮询中报告仍在运行。"""

    def __init__(self, results: list[ModelResult]) -> None:
        self.results = list(results)
        self.gets: list[str] = []

    async def submit(self, *, client_request_key: str, request: dict[str, Any]) -> ModelReceipt:
        """记录请求并受理。"""
        del client_request_key, request
        return ModelReceipt(invocation_id="invocation-idle", status="queued")

    async def get(self, invocation_id: str) -> ModelResult:
        """返回脚本中的下一状态。"""
        self.gets.append(invocation_id)
        return self.results.pop(0) if self.results else ModelResult(status="running")

    async def cancel(self, invocation_id: str) -> None:
        """当前测试不触发取消。"""
        del invocation_id

    async def lookup(self, client_request_key: str) -> ModelResult | None:
        """测试不按键找回。"""
        del client_request_key
        return None


class WaitingQuality(FakeQuality):
    """在显式放行前持续返回 pending 的质检端口。"""

    def __init__(self) -> None:
        super().__init__()
        self.ready = False

    async def get(self, inspection_id: str) -> QualityInspection:
        """等待期间只记录轮询，不伪造终态报告。"""
        if not self.ready:
            self.gets.append(inspection_id)
            return QualityInspection(inspection_id=inspection_id, status="pending")
        return await super().get(inspection_id)


def build_worker(
    tmp_path: Any, *, model: IdleModel | None = None, quality: Any = None
) -> tuple[Any, EvolutionWorker, FixedClock]:
    """装配带真实 SQLite 与可控模型/质检端口的 Worker。"""
    from ghrah_evolution.service import EvolutionService

    clock = FixedClock()
    store = EvolutionStore(tmp_path / "evolution.db", clock=clock.now)
    service = EvolutionService(store, ids=FixedIds("svc"), clock=clock)
    ports = RuntimePorts(
        evidence=FakeEvidence(evidence_items()),
        baseline=FakeBaseline(),
        stager=FakeStager(),
        quality=quality or FakeQuality(),
        publisher=FakePublisher(),
        model=model or IdleModel([]),
    )
    worker = EvolutionWorker(store, ports=ports, ids=FixedIds("wrk"), clock=clock)
    return service, worker, clock


def test_pending_model_poll_is_not_reported_as_work(tmp_path: Any, monkeypatch: Any) -> None:
    """模型在途且未到退避时间时 run_once 为 False，常驻循环只等待不空转。"""
    model = IdleModel([ModelResult(status="queued"), ModelResult(status="running")])
    service, worker, clock = build_worker(tmp_path, model=model)
    run_id = service.dispatch("run_submit", submit_payload("idle-model", "assisted.v1"))["run_id"]

    async def scenario() -> None:
        assert await worker.run_once() is True
        assert len(model.gets) == 1
        assert await worker.run_once() is False
        assert len(model.gets) == 1
        sleep_delays: list[float] = []
        original_sleep = asyncio.sleep
        stop = asyncio.Event()

        async def recording_sleep(delay: float) -> None:
            sleep_delays.append(delay)
            stop.set()
            await original_sleep(0)

        with monkeypatch.context() as patch:
            patch.setattr("ghrah_evolution.worker.asyncio.sleep", recording_sleep)
            await worker.run_forever(stop=stop, idle_seconds=0.05)
        assert sleep_delays == [0.05]
        assert len(model.gets) == 1
        clock.advance(seconds=1)
        assert await worker.run_once() is False
        assert len(model.gets) == 2
        assert await worker.run_once() is False
        assert len(model.gets) == 2

    asyncio.run(scenario())
    run = service.dispatch("run_get", {"run_id": run_id})
    assert run["status"] == "running"


def test_pending_quality_poll_is_not_reported_as_work(tmp_path: Any) -> None:
    """质检等待轮询时返回 False；就绪后的实际状态推进仍返回 True。"""
    quality = WaitingQuality()
    service, worker, _ = build_worker(tmp_path, quality=quality)
    run_id = service.dispatch("run_submit", submit_payload("idle-quality"))["run_id"]

    async def scenario() -> None:
        assert await worker.run_once() is True
        assert len(quality.gets) == 0
        assert await worker.run_once() is False
        assert len(quality.gets) == 1
        assert await worker.run_once() is False
        assert len(quality.gets) == 2
        assert service.dispatch("run_get", {"run_id": run_id})["status"] == "running"
        quality.ready = True
        assert await worker.run_once() is True
        assert await worker.run_once() is False

    asyncio.run(scenario())
    run = service.dispatch("run_get", {"run_id": run_id})
    assert run["status"] == "completed"
    assert run["candidates"][0]["stage"] == "awaiting_review"


def test_sweep_pending_quality_is_idle_and_completion_counts_once(tmp_path: Any) -> None:
    """运行已因等待质检收口时，sweep 等待返回 False，终态落地返回 True。"""
    quality = WaitingQuality()
    service, worker, _ = build_worker(tmp_path, quality=quality)
    run_id = service.dispatch("run_submit", submit_payload("idle-sweep"))["run_id"]
    asyncio.run(worker.run_once())
    with worker.store._connect() as conn:
        conn.execute("UPDATE runs SET status='completed', stage='assessing' WHERE id=?", (run_id,))

    async def scenario() -> None:
        assert await worker.assessments.sweep() is False
        quality.ready = True
        assert await worker.assessments.sweep() is True
        assert await worker.assessments.sweep() is False
        assert await worker.run_once() is False

    asyncio.run(scenario())
    run = service.dispatch("run_get", {"run_id": run_id})
    candidate = run["candidates"][0]
    assert candidate["stage"] == "awaiting_review"
    assert run["status"] == "completed"
