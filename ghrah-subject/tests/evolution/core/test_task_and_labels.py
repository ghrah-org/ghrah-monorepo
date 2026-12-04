# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""任务库、标签事件与快照的最小验收测试。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from ghrah.subject.evolution.core import (
    LabelError,
    SubtaskRecord,
    TaskLayout,
    TaskNotFoundError,
    TaskRecord,
    TaskStateError,
    TaskStore,
    append_label_event,
    label_snapshot,
    project_outcome,
    write_label_snapshot,
)


def _task(task_id: str = "task-1") -> TaskRecord:
    return TaskRecord(
        task_id=task_id,
        ability_full_name="ghrah.core",
        base_version="0.1.0",
        base_digest="sha256:base",
        pool_sha256="sha256:pool",
        report_sha256="sha256:report",
        status="created",
        created_at="2026-11-26T00:00:00+00:00",
    )


def _outcome_event(at: str, status: str = "fail") -> dict[str, object]:
    return {
        "event_id": f"e-{at}-{status}",
        "traj_id": "t1",
        "at": at,
        "source": "human",
        "kind": "outcome",
        "outcome": {
            "status": status,
            "basis": "attestation",
            "confidence": "high",
            "failure_mode": "rejected" if status == "fail" else None,
        },
        "evidence": {"kind": "review", "ref": "manual"},
    }


def test_layout_creates_expected_dirs(tmp_path: Path) -> None:
    layout = TaskLayout(tmp_path / "task-1").ensure()
    assert layout.task_json.parent == layout.root
    assert layout.ingest.is_dir()
    assert layout.trajectories.is_dir()
    assert layout.members.is_dir()
    assert layout.outcomes == layout.ingest / "outcomes"
    assert layout.member_dir("demo").name == "demo"


def test_layout_rejects_unsafe_member_key(tmp_path: Path) -> None:
    layout = TaskLayout(tmp_path / "task-1").ensure()
    with pytest.raises(Exception):
        layout.member_dir("../outside")


def test_task_store_lifecycle(tmp_path: Path) -> None:
    with TaskStore(tmp_path / "evolution.db") as store:
        created = store.create_task(_task())
        assert created.status == "created"
        assert store.get_task("task-1").task_id == "task-1"
        updated = store.update_task("task-1", status="ingesting")
        assert updated.status == "ingesting"
        with pytest.raises(TaskStateError):
            store.update_task("task-1", status="bogus")
        with pytest.raises(TaskStateError):
            store.create_task(_task())
        with pytest.raises(TaskNotFoundError):
            store.get_task("missing")


def test_task_store_subtasks(tmp_path: Path) -> None:
    with TaskStore(tmp_path / "evolution.db") as store:
        store.create_task(_task())
        record = SubtaskRecord(
            task_id="task-1",
            member_key="demo",
            member_type="skill",
            member_sha256="sha256:demo",
            status="pending",
            run_dir="members/demo",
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
            "kind": "outcome_retracted",
            "evidence": {"kind": "review", "ref": "correction"},
        },
    )
    outcome = project_outcome(label_root, "t1")
    assert outcome["status"] == "unknown"
    assert outcome["basis"] == "none"


def test_label_snapshot_is_stable_and_writable(tmp_path: Path) -> None:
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
    path = tmp_path / "ingest" / "label_snapshot.json"
    write_label_snapshot(path, first)
    payload = json.loads(path.read_text(encoding="utf-8"))
    assert payload["entries"][0]["traj_id"] == "t1"


def test_invalid_label_event_rejected(tmp_path: Path) -> None:
    with pytest.raises(LabelError):
        append_label_event(tmp_path / "label_events", {"event_id": "x"})
