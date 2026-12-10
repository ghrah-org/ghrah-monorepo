# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""CLI 最小契约：status 只读全局任务库，不复制阶段逻辑。"""

from __future__ import annotations

import json
from pathlib import Path

from ghrah.subject.evolution.core import TaskRecord, TaskStore
from ghrah.subject.evolution.core.cli import main


def test_status_prints_task(tmp_path: Path, capsys) -> None:
    out_root = tmp_path / "tasks"
    with TaskStore(out_root / "evolution.db") as store:
        store.create_task(
            TaskRecord(
                task_id="task-1",
                status="created",
                created_at="2026-11-26T00:00:00+00:00",
            ),
            {
                "task_id": "task-1",
                "ability": {"full_name": "demo.pkg"},
                "pool": {"count": 0},
            },
        )
    code = main(["status", "--root", str(out_root), "--task-id", "task-1"])
    assert code == 0
    output = json.loads(capsys.readouterr().out)
    assert output["task"]["task_id"] == "task-1"
    assert output["context"]["ability"]["full_name"] == "demo.pkg"
    assert output["subtasks"] == []
    assert output["stages"] == []
