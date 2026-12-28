# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""任务执行者与生命周期契约：认领、孤儿恢复、启动/重试、轮询与取消。"""

from __future__ import annotations

import asyncio
import threading
from pathlib import Path

from ghrah_evolution.bootstrap import build_runtime
from ghrah_evolution.core.domain.models import SubtaskRecord, TaskRecord
from ghrah_evolution.core.tasks.store import TaskStore
from ghrah_evolution.ports.executor import PipelineOutcome
from ghrah_evolution.ports.model_endpoints import ModelEndpointInfo, ResolvedModelEndpoint
from ghrah_evolution.service.config import EvolutionConfig


class _Catalog:
    """固定一个聊天端点的模型目录替身。"""

    def list(self) -> tuple[ModelEndpointInfo, ...]:
        return (ModelEndpointInfo(name="m", model_name="m", api_format="openai.chat_completions"),)

    def resolve(self, name: str) -> ResolvedModelEndpoint:
        return ResolvedModelEndpoint(
            name=name,
            url="http://127.0.0.1:9/v1/chat/completions",
            model="m",
            api_key=None,
            api_format="openai.chat_completions",
        )


class _Runner:
    """记录被执行的 task_id 的流水线替身。"""

    def __init__(self) -> None:
        self.ran: list[str] = []

    def run(self, task_id, *, mode, target, cancel_event) -> PipelineOutcome:
        del mode, target, cancel_event
        self.ran.append(task_id)
        return PipelineOutcome(status="done", decision=None)


class _BlockingRunner:
    """等待取消信号的流水线替身，用于验证执行者停机时通知取消。"""

    def __init__(self) -> None:
        self.started = threading.Event()
        self.cancel_seen = threading.Event()

    def run(self, task_id, *, mode, target, cancel_event) -> PipelineOutcome:
        del task_id, mode, target
        self.started.set()
        if cancel_event.wait(5):
            self.cancel_seen.set()
        return PipelineOutcome(status="rejected", decision=None)


def _config(root: Path) -> EvolutionConfig:
    return EvolutionConfig(root=root, default_model="test", mode="ingest")


def _context(task_id: str) -> dict[str, object]:
    return {
        "task_id": task_id,
        "ability": {"full_name": "demo.cutter", "version": "0.1.0"},
        "pool": {"count": 0},
        "request": {"model_endpoint": "test", "mode": "ingest"},
    }


def _task(root: Path, task_id: str) -> None:
    with TaskStore(root / "evolution.db") as store:
        store.create_task(
            TaskRecord(
                task_id=task_id,
                status="created",
                created_at="2026-11-26T00:00:00Z",
            ),
            _context(task_id),
        )


def _runtime(tmp_path: Path, runner=None):
    return build_runtime(
        _config(tmp_path),
        runner=runner or _Runner(),
        model_catalog=_Catalog(),
        interval=0.01,
    )


def test_claim_next_only_claims_queued_tasks(tmp_path: Path) -> None:
    _task(tmp_path, "t1")
    executor = _runtime(tmp_path).executor
    assert executor.claim_next() is None
    with TaskStore(tmp_path / "evolution.db") as store:
        assert store.get_task("t1").status == "created"
        assert store.enqueue_task("t1")
    assert executor.claim_next() == "t1"
    with TaskStore(tmp_path / "evolution.db") as store:
        assert store.get_task("t1").status == "ingesting"
    assert executor.claim_next() is None


def test_recover_orphans_requeues_intermediate_task(tmp_path: Path) -> None:
    _task(tmp_path, "t1")
    with TaskStore(tmp_path / "evolution.db") as store:
        store.update_task("t1", status="running")
    executor = _runtime(tmp_path).executor
    assert executor.recover_orphans() == 1
    with TaskStore(tmp_path / "evolution.db") as store:
        task = store.get_task("t1")
        assert task.status == "queued"
        assert task.error_code == "worker_restarted"


async def test_start_enqueues_and_claims_created_task(tmp_path: Path) -> None:
    _task(tmp_path, "t1")
    runtime = _runtime(tmp_path)
    executed: list[str] = []

    async def fake_execute(task_id: str) -> None:
        executed.append(task_id)

    runtime.executor.execute_claim = fake_execute  # type: ignore[method-assign]
    result = await runtime.lifecycle.start("t1")
    assert result.job == "queued"
    await asyncio.sleep(0)
    assert executed == ["t1"]
    with TaskStore(tmp_path / "evolution.db") as store:
        assert store.get_task("t1").status == "ingesting"


async def test_retry_failed_task_resets_state_and_subtasks(tmp_path: Path) -> None:
    _task(tmp_path, "t1")
    with TaskStore(tmp_path / "evolution.db") as store:
        store.begin_stage("t1", "ingest")
        store.record_stage("t1", "ingest", {"schema_version": 2})
        store.update_task("t1", status="failed", error_code="run_error")
        store.create_subtask(
            SubtaskRecord(
                task_id="t1",
                member_key="demo-skill",
                member_type="skill",
                member_sha256="sha256:skill",
                status="succeeded",
                attempts=1,
            )
        )
    runtime = _runtime(tmp_path)
    executed: list[str] = []

    async def fake_execute(task_id: str) -> None:
        executed.append(task_id)

    runtime.executor.execute_claim = fake_execute  # type: ignore[method-assign]
    result = await runtime.lifecycle.retry("t1")
    assert result.job == "queued"
    await asyncio.sleep(0)
    assert executed == ["t1"]
    with TaskStore(tmp_path / "evolution.db") as store:
        assert store.get_task("t1").status == "ingesting"
        assert store.list_subtasks("t1") == ()
        assert store.list_states("t1") == ()


async def test_retry_rejects_task_not_failed(tmp_path: Path) -> None:
    _task(tmp_path, "t1")
    runtime = _runtime(tmp_path)
    result = await runtime.lifecycle.retry("t1")
    assert result.job == "not_pending"
    assert result.status == "created"


async def test_executor_loop_executes_queued_task(tmp_path: Path) -> None:
    runner = _Runner()
    runtime = _runtime(tmp_path, runner)
    _task(tmp_path, "t1")
    with TaskStore(tmp_path / "evolution.db") as store:
        assert store.enqueue_task("t1")
    runtime.start()
    try:
        for _ in range(100):
            if runner.ran:
                break
            await asyncio.sleep(0.01)
    finally:
        await runtime.aclose()
    assert runner.ran == ["t1"]
    with TaskStore(tmp_path / "evolution.db") as store:
        assert store.get_task("t1").status == "ingesting"


async def test_executor_stop_signals_running_job_to_cancel(tmp_path: Path) -> None:
    runner = _BlockingRunner()
    runtime = _runtime(tmp_path, runner)
    _task(tmp_path, "t1")
    with TaskStore(tmp_path / "evolution.db") as store:
        assert store.enqueue_task("t1")
    runtime.start()
    assert await asyncio.to_thread(runner.started.wait, 2)
    await runtime.aclose()
    assert runner.cancel_seen.wait(2)
    assert not runtime.executor.running


def test_cancel_without_job_returns_false(tmp_path: Path) -> None:
    executor = _runtime(tmp_path).executor
    assert executor.cancel("t1") is False
    assert executor.is_running("t1") is False
