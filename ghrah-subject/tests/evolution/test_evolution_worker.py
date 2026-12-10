# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""Evolution worker 的数据库扫描与领取契约测试。"""

from __future__ import annotations

import asyncio
from pathlib import Path

from ghrah.subject.evolution.core.domain.models import SubtaskRecord, TaskRecord
from ghrah.subject.evolution.core.tasks.store import TaskStore
from ghrah.subject.evolution.service import EvolutionConfig, EvolutionService
from ghrah.subject.evolution.worker import EvolutionWorker


def _config(root: Path) -> EvolutionConfig:
    return EvolutionConfig(root=root, default_model="test", mode="ingest")


def _context(task_id: str) -> dict[str, object]:
    return {
        "task_id": task_id,
        "ability": {"full_name": "demo.cutter", "version": "0.1.0"},
        "pool": {"count": 0},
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


def test_claim_next_only_claims_queued_tasks(tmp_path: Path) -> None:
    _task(tmp_path, "t1")
    service = EvolutionService(_config(tmp_path))
    assert service.claim_next() is None
    with TaskStore(tmp_path / "evolution.db") as store:
        assert store.get_task("t1").status == "created"
        assert store.enqueue_task("t1")
    assert service.claim_next() == "t1"
    with TaskStore(tmp_path / "evolution.db") as store:
        assert store.get_task("t1").status == "ingesting"
    assert service.claim_next() is None


def test_recover_orphans_requeues_intermediate_task(tmp_path: Path) -> None:
    _task(tmp_path, "t1")
    with TaskStore(tmp_path / "evolution.db") as store:
        store.update_task("t1", status="running")
    service = EvolutionService(_config(tmp_path))
    assert service.recover_orphans() == 1
    with TaskStore(tmp_path / "evolution.db") as store:
        assert store.get_task("t1").status == "queued"


async def test_start_enqueues_and_claims_created_task(tmp_path: Path) -> None:
    _task(tmp_path, "t1")
    service = EvolutionService(_config(tmp_path))
    executed: list[str] = []

    async def fake_execute(task_id: str) -> None:
        executed.append(task_id)

    service.execute_claim = fake_execute  # type: ignore[method-assign]
    result = await service.start("t1")
    assert result["job"] == "queued"
    await asyncio.sleep(0)
    assert executed == ["t1"]
    with TaskStore(tmp_path / "evolution.db") as store:
        assert store.get_task("t1").status == "ingesting"


async def test_retry_failed_task_resets_state_and_artifacts(tmp_path: Path) -> None:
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
    service = EvolutionService(_config(tmp_path))
    executed: list[str] = []

    async def fake_execute(task_id: str) -> None:
        executed.append(task_id)

    service.execute_claim = fake_execute  # type: ignore[method-assign]
    result = await service.retry("t1")
    assert result["job"] == "queued"
    await asyncio.sleep(0)
    assert executed == ["t1"]
    with TaskStore(tmp_path / "evolution.db") as store:
        assert store.get_task("t1").status == "ingesting"
        assert store.list_subtasks("t1") == ()
        assert store.list_states("t1") == ()


async def test_worker_executes_claimed_task() -> None:
    class FakeService:
        def __init__(self) -> None:
            self.pending = ["t1"]
            self.executed: list[str] = []

        def claim_next(self) -> str | None:
            return self.pending.pop(0) if self.pending else None

        def recover_orphans(self) -> int:
            return 0

        async def execute_claim(self, task_id: str) -> None:
            self.executed.append(task_id)

    fake = FakeService()
    worker = EvolutionWorker(fake, interval=0.01)  # type: ignore[arg-type]
    worker.start()
    for _ in range(50):
        if fake.executed:
            break
        await asyncio.sleep(0.01)
    await worker.stop()
    assert fake.executed == ["t1"]
