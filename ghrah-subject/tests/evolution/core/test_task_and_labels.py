# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""任务库、标签事件与快照的最小验收测试。"""

from __future__ import annotations

from pathlib import Path

import pytest

from ghrah.subject.evolution.core import (
    LabelError,
    SubtaskRecord,
    TaskNotFoundError,
    TaskRecord,
    TaskStateError,
    TaskStore,
    append_label_event,
    label_snapshot,
    project_outcome,
)


def _task(task_id: str = "task-1") -> TaskRecord:
    return TaskRecord(
        task_id=task_id,
        status="created",
        created_at="2026-11-26T00:00:00+00:00",
    )


def _context(task_id: str = "task-1") -> dict[str, object]:
    return {
        "task_id": task_id,
        "ability": {"full_name": "ghrah.core", "version": "0.1.0"},
        "pool": {"count": 1},
        "members": [],
    }


def _outcome_event(at: str, status: str = "fail") -> dict[str, object]:
    return {
        "event_id": f"e-{at}-{status}",
        "traj_id": "t1",
        "at": at,
        "source": "human",
        "kind": "label",
        "label": {
            "status": status,
            "basis": "attestation",
            "confidence": "high",
            "failure_mode": "rejected" if status == "fail" else None,
        },
        "evidence": {"kind": "review", "ref": "manual"},
    }


def test_task_store_lifecycle(tmp_path: Path) -> None:
    with TaskStore(tmp_path / "evolution.db") as store:
        created = store.create_task(_task(), _context())
        assert created.status == "created"
        assert store.get_task("task-1").task_id == "task-1"
        updated = store.update_task("task-1", status="ingesting")
        assert updated.status == "ingesting"
        with pytest.raises(TaskStateError):
            store.update_task("task-1", status="bogus")
        with pytest.raises(TaskStateError):
            store.create_task(_task(), _context())
        with pytest.raises(TaskNotFoundError):
            store.get_task("missing")


def test_task_store_stage_order_and_delete_from(tmp_path: Path) -> None:
    with TaskStore(tmp_path / "evolution.db") as store:
        store.create_task(_task(), _context())
        for index, stage in enumerate(
            ("ingest", "analysis", "synthesis", "aggregate", "evaluation")
        ):
            store.record_stage("task-1", stage, {"index": index})
        assert [state.stage for state in store.list_states("task-1")] == [
            "ingest",
            "analysis",
            "synthesis",
            "aggregate",
            "evaluation",
        ]
        assert store.delete_states("task-1", from_stage="synthesis") == 3
        assert [state.stage for state in store.list_states("task-1")] == [
            "ingest",
            "analysis",
        ]


def test_task_view_bundle_and_summary(tmp_path: Path) -> None:
    from ghrah.subject.evolution.service import EvolutionConfig, EvolutionService

    with TaskStore(tmp_path / "evolution.db") as store:
        store.create_task(_task(), _context())
        store.update_task(
            "task-1",
            status="done",
            started_at="2026-11-26T00:00:00+00:00",
            finished_at="2026-11-26T00:00:00.500000+00:00",
        )
        for stage in ("ingest", "analysis", "synthesis", "aggregate", "evaluation"):
            store.record_stage("task-1", stage, {"schema_version": 2, "stage": stage})
        bundle = store.get_task_view_bundle("task-1")
        assert bundle.context.context_bytes > 0
        assert all(item.payload_bytes > 0 for item in bundle.states)
        summary = store.list_task_summaries(limit=10)
    assert summary[0]["task_id"] == "task-1"
    assert summary[0]["payload_bytes"] > 0

    service = EvolutionService(EvolutionConfig(root=tmp_path))
    view = service.get_view("task-1")
    assert view["schema_version"] == "evolution.task-view/1"
    assert view["task"]["duration_ms"] == 500
    assert view["storage"]["rows"]["task_state"] == 5
    assert view["storage"]["bytes"]["context_plus_stages"] > 0
    assert view["capabilities"]["refresh"] is True
    assert view["etag"].startswith('"sha256:')
    assert service.get_view("task-1")["etag"] == view["etag"]
    listed = service.list_task_summaries(limit=1)
    assert listed["items"][0]["task_id"] == "task-1"
    assert listed["next_cursor"] is None


def test_task_store_subtasks(tmp_path: Path) -> None:
    with TaskStore(tmp_path / "evolution.db") as store:
        store.create_task(_task(), _context())
        record = SubtaskRecord(
            task_id="task-1",
            member_key="demo",
            member_type="skill",
            member_sha256="sha256:demo",
            status="pending",
            attempts=0,
        )
        store.create_subtask(record)
        assert store.get_subtask("task-1", "demo").status == "pending"
        updated = store.update_subtask("task-1", "demo", status="succeeded", attempts=1)
        assert updated.status == "succeeded"
        assert store.list_subtasks("task-1")[0].attempts == 1
        with pytest.raises(TaskNotFoundError):
            store.update_subtask("task-1", "missing", status="failed")


def test_label_projection_uses_latest_event(tmp_path: Path) -> None:
    label_root = tmp_path / "label_events"
    append_label_event(label_root, _outcome_event("2026-11-26T00:00:00+00:00", "fail"))
    assert project_outcome(label_root, "t1")["status"] == "fail"
    append_label_event(label_root, _outcome_event("2026-11-26T01:00:00+00:00", "pass"))
    assert project_outcome(label_root, "t1")["status"] == "pass"


def test_label_retraction_returns_unknown(tmp_path: Path) -> None:
    label_root = tmp_path / "label_events"
    append_label_event(label_root, _outcome_event("2026-11-26T00:00:00+00:00", "fail"))
    append_label_event(
        label_root,
        {
            "event_id": "retract-1",
            "traj_id": "t1",
            "at": "2026-11-26T02:00:00+00:00",
            "source": "human",
            "kind": "label_retracted",
            "evidence": {"kind": "review", "ref": "correction"},
        },
    )
    outcome = project_outcome(label_root, "t1")
    assert outcome["status"] == "unknown"
    assert outcome["basis"] == "none"


def test_label_snapshot_is_stable(tmp_path: Path) -> None:
    label_root = tmp_path / "label_events"
    append_label_event(label_root, _outcome_event("2026-11-26T00:00:00+00:00", "pass"))
    first = label_snapshot(
        label_root,
        as_of="2026-11-26T03:00:00+00:00",
        traj_ids=["t1"],
    )
    second = label_snapshot(
        label_root,
        as_of="2026-11-26T03:00:00+00:00",
        traj_ids=["t1"],
    )
    assert first == second
    assert first["count"] == 1
    assert first["entries"][0]["traj_id"] == "t1"


def test_invalid_label_event_rejected(tmp_path: Path) -> None:
    with pytest.raises(LabelError):
        append_label_event(tmp_path / "label_events", {"event_id": "x"})
