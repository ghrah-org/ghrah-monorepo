"""模型网关的持久幂等、取消屏障与恢复边界。"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from ghrah_model_gateway import (
    GatewayRequestError,
    GatewayStore,
    ManagedModelGateway,
    ModelRequest,
    ModelResult,
    TransportError,
)


class Clock:
    """可推进的 UTC 时钟。"""

    def __init__(self) -> None:
        self.current = datetime(2026, 12, 22, 8, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.current

    def advance(self, seconds: int) -> None:
        self.current += timedelta(seconds=seconds)


class Transport:
    """可编程的模型传输替身。"""

    def __init__(
        self,
        result: ModelResult | None = None,
        error: Exception | None = None,
        *,
        release: asyncio.Event | None = None,
    ) -> None:
        self.result = result
        self.error = error
        self.release = release
        self.calls: list[tuple[ModelRequest, str]] = []

    async def complete(self, request: ModelRequest, *, invocation_id: str) -> ModelResult:
        self.calls.append((request, invocation_id))
        if self.release is not None:
            await self.release.wait()
        if self.error is not None:
            raise self.error
        assert self.result is not None
        return self.result


def make(
    tmp_path: Path, transport: Any, *, clock: Clock | None = None
) -> tuple[ManagedModelGateway, GatewayStore, Clock]:
    actual_clock = clock or Clock()
    store = GatewayStore(tmp_path / "gateway.sqlite3")
    store.initialize()
    gateway = ManagedModelGateway(
        store,
        transport,
        allowed_purposes=frozenset({"review.quality"}),
        clock=actual_clock,
    )
    return gateway, store, actual_clock


def request(**overrides: Any) -> ModelRequest:
    values: dict[str, Any] = {
        "purpose": "review.quality",
        "system_prompt": "只输出结构化审阅意见。",
        "user_content": "请审阅这段 Skill 文本。",
        "response_schema": {"type": "object"},
        "max_output_tokens": 256,
        "timeout_seconds": 3,
    }
    values.update(overrides)
    return ModelRequest(**values)


def test_request_round_trip_and_validation() -> None:
    original = request()
    assert ModelRequest.from_dict(original.to_dict()) == original
    with pytest.raises(ValueError):
        ModelRequest.from_dict({**original.to_dict(), "extra": True})
    with pytest.raises(ValueError):
        request(timeout_seconds=0)


@pytest.mark.asyncio
async def test_submit_is_persistent_idempotent_and_conflicts(tmp_path: Path) -> None:
    result = ModelResult(
        status="succeeded", output_text="审阅完成", model="managed-a", usage={"tokens": 12}
    )
    transport = Transport(result)
    gateway, store, _clock = make(tmp_path, transport)
    created = await gateway.submit("inspection:1:review", request())
    assert created.status == "queued"
    same = await gateway.submit("inspection:1:review", request())
    assert same == created
    with pytest.raises(GatewayRequestError) as conflict:
        await gateway.submit("inspection:1:review", request(user_content="另一份材料"))
    assert conflict.value.code == "IDEMPOTENCY_CONFLICT"
    with pytest.raises(GatewayRequestError) as purpose:
        await gateway.submit("inspection:2:review", request(purpose="unknown"))
    assert purpose.value.code == "UNSUPPORTED_PURPOSE"
    assert await gateway.execute_next() is True
    assert await gateway.execute_next() is False
    done = await gateway.get(created.invocation_id)
    assert (done.status, done.output_text, done.model, done.attempts) == (
        "succeeded",
        "审阅完成",
        "managed-a",
        1,
    )
    assert done.usage == {"tokens": 12}
    store.close()
    reopened = GatewayStore(tmp_path / "gateway.sqlite3")
    reopened.initialize()
    try:
        again = ManagedModelGateway(
            reopened, transport, allowed_purposes=frozenset({"review.quality"})
        )
        assert await again.lookup("inspection:1:review") == done
    finally:
        reopened.close()


class HangingTransport:
    """永不返回的传输替身，用于验证网关自己的超时预算。"""

    async def complete(self, request: ModelRequest, *, invocation_id: str) -> ModelResult:
        await asyncio.Event().wait()
        raise AssertionError("不可达")


@pytest.mark.asyncio
async def test_failed_and_timed_out_invocations_keep_stable_errors(tmp_path: Path) -> None:
    error_transport = Transport(error=TransportError("RATE_LIMITED", "供应商限流", retryable=True))
    gateway, store, _clock = make(tmp_path / "rate", error_transport)
    failed = await gateway.submit("rate", request())
    assert await gateway.execute_next() is True
    view = await gateway.get(failed.invocation_id)
    assert (view.status, view.error_code, view.retryable) == ("failed", "RATE_LIMITED", True)
    assert view.output_text is None
    store.close()

    gateway2, store2, _clock2 = make(tmp_path / "timeout", HangingTransport())
    timed = await gateway2.submit("slow", request(timeout_seconds=1))
    assert await gateway2.execute_next() is True
    timeout = await gateway2.get(timed.invocation_id)
    assert (timeout.status, timeout.error_code, timeout.retryable) == (
        "failed",
        "MODEL_TIMEOUT",
        True,
    )
    assert timeout.output_text is None
    store2.close()


@pytest.mark.asyncio
async def test_in_flight_cancel_discards_late_success(tmp_path: Path) -> None:
    clock = Clock()
    release = asyncio.Event()
    transport = Transport(
        ModelResult(status="succeeded", output_text="迟到", model="m"), release=release
    )
    gateway, store, _ = make(tmp_path, transport, clock=clock)
    job = await gateway.submit("cancel-in-flight", request(timeout_seconds=10))
    runner = asyncio.create_task(gateway.execute_next())
    for _ in range(20):
        if transport.calls:
            break
        await asyncio.sleep(0)
    assert await gateway.cancel(job.invocation_id) is True
    release.set()
    assert await runner is True
    final = await gateway.get(job.invocation_id)
    assert final.status == "cancelled"
    assert final.output_text is None and final.model is None
    assert final.error_code is None
    store.close()


@pytest.mark.asyncio
async def test_queued_cancel_never_calls_transport(tmp_path: Path) -> None:
    transport = Transport(ModelResult(status="succeeded", output_text="不应调用"))
    gateway, store, _ = make(tmp_path, transport)
    job = await gateway.submit("cancel-queued", request())
    assert await gateway.cancel(job.invocation_id) is True
    assert await gateway.cancel(job.invocation_id) is False
    assert await gateway.execute_next() is False
    assert transport.calls == []
    assert (await gateway.get(job.invocation_id)).status == "cancelled"
    store.close()


@pytest.mark.asyncio
async def test_recovery_marks_orphans_without_blind_retry(tmp_path: Path) -> None:
    transport = Transport(ModelResult(status="succeeded", output_text="ok"))
    gateway, store, clock = make(tmp_path, transport)
    job = await gateway.submit("orphan", request())
    assert gateway.store.claim_next(clock()) is not None
    assert gateway.recover_orphans() == 1
    failed = await gateway.get(job.invocation_id)
    assert (failed.status, failed.error_code, failed.retryable) == ("failed", "UNKNOWN", True)
    assert transport.calls == []
    store.close()
