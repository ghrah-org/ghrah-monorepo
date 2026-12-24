# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""T4 聚合：内存合成结果 → 临时候选包 → 安装。"""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest
from ghrah_evolution.core import (
    TaskRecord,
    TaskStateError,
    TaskStore,
    build_release_stage,
    install_package,
    rollback_task,
)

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


def _context(base: Path) -> dict[str, object]:
    return {
        "task_id": "task-1",
        "ability": {
            "full_name": "demo.pkg",
            "version": "1.2.3",
            "digest": "sha256:base",
            "package_root": str(base),
        },
        "members": [{"key": "demo-skill", "type": "skill", "member_sha256": "sha256:demo"}],
    }


def test_build_release_stage_creates_temporary_package(tmp_path: Path) -> None:
    base = _base(tmp_path)
    synthesis = {
        "members": [
            {
                "member_key": "demo-skill",
                "status": "succeeded",
                "changed_files": {"SKILL.md": SKILL},
                "removed_files": [],
                "patch_changes": 1,
            }
        ]
    }
    payload, package = build_release_stage("task-1", context=_context(base), synthesis=synthesis)
    assert payload["status"] == "ready"
    assert payload["ability"]["new_version"] == "1.2.4"
    assert package is not None
    try:
        assert (package / "skills" / "demo-skill" / "SKILL.md").read_text(encoding="utf-8") == SKILL
        assert "version: 1.2.4" in (package / "ability.yaml").read_text(encoding="utf-8")
    finally:
        shutil.rmtree(package.parent)


def test_no_changes_returns_no_patch(tmp_path: Path) -> None:
    base = _base(tmp_path)
    payload, package = build_release_stage(
        "task-1",
        context=_context(base),
        synthesis={"members": [{"member_key": "demo-skill", "changed_files": {}}]},
    )
    assert payload["status"] == "no_patch"
    assert package is None


def test_install_package_and_rollback(tmp_path: Path) -> None:
    base = _base(tmp_path)
    payload, package = build_release_stage(
        "task-1",
        context=_context(base),
        synthesis={
            "members": [
                {
                    "member_key": "demo-skill",
                    "status": "succeeded",
                    "changed_files": {"SKILL.md": SKILL},
                    "removed_files": [],
                    "patch_changes": 1,
                }
            ]
        },
    )
    assert package is not None
    install_root = tmp_path / "install"
    try:
        installed = install_package(package, install_root=install_root)
        assert installed["version"] == "1.2.4"
        assert installed["full_name"] == "demo.pkg"
    finally:
        shutil.rmtree(package.parent)

    out_root = tmp_path / "tasks"
    with TaskStore(out_root / "evolution.db") as store:
        store.create_task(
            TaskRecord(
                task_id="task-1",
                status="done",
                result_version="1.2.4",
                created_at="2026-11-26T00:00:00Z",
            ),
            _context(base),
        )
    with pytest.raises(TaskStateError, match="未提供能力包卸载或版本回退接口"):
        rollback_task("task-1", root=out_root, install_root=install_root)
    # 当前 Core 没有卸载/回退接口：已安装版本与任务记录都必须保持原样。
    assert (install_root / "demo" / "pkg" / "1.2.4").is_dir()
    with TaskStore(out_root / "evolution.db") as store:
        task = store.get_task("task-1")
        assert task.status == "done"
        assert task.result_version == "1.2.4"
    assert payload["status"] == "ready"
