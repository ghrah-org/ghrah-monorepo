# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""T4 聚合：成员候选文件 → 完整候选版本。"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import yaml

from ghrah.subject.evolution.core import (
    TaskLayout,
    TaskRecord,
    TaskStore,
    adopt_task,
    aggregate_task,
    rollback_task,
)
from ghrah.subject.evolution.core.release.versioning import create_ability_version

SKILL = """---
name: demo-skill
description: Demo skill.
metadata:
  title: Demo
---

# Demo

- new
"""


def _base(tmp_path: Path) -> Path:
    root = tmp_path / "base"
    (root / "skills" / "demo-skill").mkdir(parents=True)
    (root / "ability.yaml").write_text(
        "format: ghrah.ability-definition\n"
        "schema_version: '2'\n"
        "identity:\n"
        "  namespace: demo\n"
        "  name: pkg\n"
        "  version: 1.2.3\n"
        "title: Demo\n"
        "description: Demo package.\n"
        "members: []\n",
        encoding="utf-8",
        newline="\n",
    )
    (root / "skills" / "demo-skill" / "SKILL.md").write_text(
        SKILL.replace("- new", "- old"), encoding="utf-8", newline="\n"
    )
    return root


def test_aggregate_creates_candidate_and_delta(tmp_path: Path) -> None:
    base = _base(tmp_path)
    out_root = tmp_path / "tasks"
    layout = TaskLayout(out_root / "task-1").ensure()
    layout.task_json.write_text(
        json.dumps(
            {
                "task_id": "task-1",
                "ability": {
                    "full_name": "demo.pkg",
                    "version": "1.2.3",
                    "digest": "sha256:base",
                    "package_root": str(base),
                },
            },
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    patch = layout.members / "demo-skill" / "patch" / "files"
    patch.mkdir(parents=True)
    (patch / "SKILL.md").write_text(SKILL, encoding="utf-8", newline="\n")
    with TaskStore(layout.task_db) as store:
        store.create_task(
            TaskRecord(
                task_id="task-1",
                ability_full_name="demo.pkg",
                base_version="1.2.3",
                base_digest="sha256:base",
                pool_sha256="sha256:pool",
                report_sha256="sha256:report",
                status="running",
                created_at="2026-11-26T00:00:00+00:00",
            )
        )
    result = aggregate_task("task-1", root=out_root)
    assert result["status"] == "evaluating"
    assert result["version"] == "1.2.4"
    candidate = out_root / "task-1" / "candidate"
    assert (candidate / "skills" / "demo-skill" / "SKILL.md").read_text(encoding="utf-8") == SKILL
    manifest = (candidate / "ability.yaml").read_text(encoding="utf-8")
    assert "version: 1.2.4" in manifest
    delta = yaml.safe_load((out_root / "task-1" / "delta.yaml").read_text(encoding="utf-8"))
    assert delta["candidate_version"] == "1.2.4"
    with TaskStore(layout.task_db) as store:
        assert store.get_task("task-1").status == "evaluating"
        assert store.get_task("task-1").result_version == "1.2.4"


def test_adopt_and_rollback_candidate(tmp_path: Path) -> None:
    base = _base(tmp_path)
    candidate = tmp_path / "candidate"
    create_ability_version(
        base,
        candidate,
        file_updates={"skills/demo-skill/SKILL.md": SKILL},
    )
    out_root = tmp_path / "tasks"
    layout = TaskLayout(out_root / "task-1").ensure()
    layout.task_json.write_text(
        json.dumps(
            {
                "task_id": "task-1",
                "ability": {"full_name": "demo.pkg", "version": "1.2.3"},
            }
        )
        + "\n",
        encoding="utf-8",
    )
    (layout.root / "evaluation.yaml").write_text(
        yaml.safe_dump({"decision": "adopt"}, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
        newline="\n",
    )
    with TaskStore(layout.task_db) as store:
        store.create_task(
            TaskRecord(
                task_id="task-1",
                ability_full_name="demo.pkg",
                base_version="1.2.3",
                base_digest="sha256:base",
                pool_sha256="sha256:pool",
                report_sha256="sha256:report",
                status="evaluating",
                created_at="2026-11-26T00:00:00+00:00",
            )
        )
    shutil.copytree(candidate, layout.candidate)
    install_root = tmp_path / "install"
    adopted = adopt_task("task-1", root=out_root, install_root=install_root)
    assert adopted["version"] == "1.2.4"
    assert (install_root / "demo" / "pkg" / "1.2.4").is_dir()
    with TaskStore(layout.task_db) as store:
        assert store.get_task("task-1").status == "done"
    rolled = rollback_task("task-1", root=out_root, install_root=install_root)
    assert rolled["removed"] == ["1.2.4"]
    assert not (install_root / "demo" / "pkg" / "1.2.4").exists()
