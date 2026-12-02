# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""CLI 最小契约：status 只读任务库，不复制阶段逻辑。"""

from __future__ import annotations

import json
from pathlib import Path

from ghrah.subject.evolution.core import TaskLayout, TaskRecord, TaskStore
from ghrah.subject.evolution.core.cli import main


def test_status_prints_task(tmp_path: Path, capsys) -> None:
    out_root = tmp_path / "tasks"
    layout = TaskLayout(out_root / "task-1").ensure()
    layout.task_json.write_text(json.dumps({"task_id": "task-1"}) + "\n", encoding="utf-8")
    with TaskStore(layout.task_db) as store:
        store.create_task(
            TaskRecord(
                task_id="task-1",
                ability_full_name="demo.pkg",
                base_version="1.0.0",
                base_digest="sha256:base",
                pool_sha256="sha256:pool",
                report_sha256="sha256:report",
                status="created",
                created_at="2026-11-26T00:00:00+00:00",
            )
        )
    code = main(["status", "--root", str(out_root), "--task-id", "task-1"])
    assert code == 0
    output = json.loads(capsys.readouterr().out)
    assert output["task"]["task_id"] == "task-1"
    assert output["subtasks"] == []
