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


def _task(root: Path, task_id: str) -> None:
    task_dir = root / task_id
    task_dir.mkdir(parents=True)
    (task_dir / "task.json").write_text("{}", encoding="utf-8")
    with TaskStore(task_dir / "evolution.db") as store:
        store.create_task(
            TaskRecord(
                task_id=task_id,
                ability_full_name="demo.cutter",
                base_version="0.1.0",
                base_digest="sha256:" + "0" * 64,
                pool_sha256="sha256:" + "1" * 64,
                report_sha256="sha256:" + "2" * 64,
                status="created",
                created_at="2026-11-26T00:00:00Z",
            )
        )


def test_claim_next_only_claims_queued_tasks(tmp_path: Path) -> None:
    _task(tmp_path, "t1")
    service = EvolutionService(_config(tmp_path))
    assert service.claim_next() is None
    with TaskStore(tmp_path / "t1" / "evolution.db") as store:
        assert store.get_task("t1").status == "created"
        assert store.enqueue_task("t1")
    assert service.claim_next() == "t1"
    with TaskStore(tmp_path / "t1" / "evolution.db") as store:
        assert store.get_task("t1").status == "ingesting"
    assert service.claim_next() is None


def test_recover_orphans_requeues_intermediate_task(tmp_path: Path) -> None:
    _task(tmp_path, "t1")
    with TaskStore(tmp_path / "t1" / "evolution.db") as store:
        store.update_task("t1", status="running")
    service = EvolutionService(_config(tmp_path))
    assert service.recover_orphans() == 1
    with TaskStore(tmp_path / "t1" / "evolution.db") as store:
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
    with TaskStore(tmp_path / "t1" / "evolution.db") as store:
        assert store.get_task("t1").status == "ingesting"


async def test_retry_failed_task_resets_state_and_artifacts(tmp_path: Path) -> None:
    _task(tmp_path, "t1")
    task_dir = tmp_path / "t1"
    (task_dir / "ingest").mkdir()
    (task_dir / "ingest" / "label_snapshot.json").write_text("{}", encoding="utf-8")
    (task_dir / "ingest" / "goal_report.json").write_text("{}", encoding="utf-8")
    (task_dir / "trajectories").mkdir()
    (task_dir / "trajectories" / "stale.json").write_text("{}", encoding="utf-8")
    (task_dir / "run_error.json").write_text("{}", encoding="utf-8")
    with TaskStore(task_dir / "evolution.db") as store:
        store.update_task("t1", status="failed", error_code="run_error")
        store.create_subtask(
            SubtaskRecord(
                task_id="t1",
                member_key="demo-skill",
                member_type="skill",
                member_sha256="sha256:skill",
                status="succeeded",
                run_dir=str(task_dir / "members" / "demo-skill"),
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
    assert (task_dir / "ingest" / "label_snapshot.json").is_file()
    assert not (task_dir / "ingest" / "goal_report.json").exists()
    assert not any(path.is_file() for path in (task_dir / "trajectories").rglob("*"))
    assert not (task_dir / "run_error.json").exists()
    with TaskStore(task_dir / "evolution.db") as store:
        assert store.get_task("t1").status == "ingesting"
        assert store.list_subtasks("t1") == ()


async def test_ingest_mode_marks_task_done_and_writes_report(tmp_path: Path, monkeypatch) -> None:
    _task(tmp_path, "t1")
    service = EvolutionService(_config(tmp_path))

    class FakeChatFormat:
        model = "fake-model"

    class FakeAgentsConfig:
        def resolve_model_endpoint(self, endpoint: str):
            return endpoint

        def close(self) -> None:
            return None

    monkeypatch.setattr("agentconf.AgentsConfig", FakeAgentsConfig)
    monkeypatch.setattr("ghrah.llm.factory.LLMFactory.create", lambda resolved: FakeChatFormat())

    def fake_run_task(task_id: str, *, out_root, judge, now=None):
        return {
            "task_id": task_id,
            "status": "running",
            "goal_report": None,
            "participation": None,
        }

    monkeypatch.setattr("ghrah.subject.evolution.service.run_task", fake_run_task)
    service._run_sync("t1")
    with TaskStore(tmp_path / "t1" / "evolution.db") as store:
        assert store.get_task("t1").status == "done"
    report = (tmp_path / "t1" / "report.json").read_text(encoding="utf-8")
    assert '"mode": "ingest"' in report
    assert '"status": "done"' in report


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
