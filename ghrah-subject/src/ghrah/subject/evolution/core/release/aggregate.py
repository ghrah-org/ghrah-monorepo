# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""聚合：把成员候选文件合成一个完整候选版本。

版本创建调用 ``ghrah.subject.evolution.core.release.versioning``；本模块只负责收集成员产物、
写 delta 摘要与推进任务状态。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import yaml

from ghrah.subject.evolution.core.domain.errors import TaskStateError
from ghrah.subject.evolution.core.domain.layout import TaskLayout
from ghrah.subject.evolution.core.release.versioning import VersionResult, create_ability_version
from ghrah.subject.evolution.core.tasks.store import TaskStore

__all__ = ["aggregate_task"]


def _member_changes(layout: TaskLayout) -> tuple[dict[str, str], list[dict[str, Any]]]:
    updates: dict[str, str] = {}
    changes: list[dict[str, Any]] = []
    if not layout.members.is_dir():
        return updates, changes
    for member_dir in sorted(layout.members.iterdir()):
        if not member_dir.is_dir():
            continue
        patch_files = member_dir / "patch" / "files"
        if not patch_files.is_dir():
            continue
        changes_path = member_dir / "patch" / "changes.json"
        if changes_path.is_file():
            try:
                changes_payload = json.loads(changes_path.read_text(encoding="utf-8"))
            except OSError, json.JSONDecodeError:
                changes_payload = {}
            if int(changes_payload.get("patch_changes") or 0) == 0:
                continue
        files = sorted(path for path in patch_files.rglob("*") if path.is_file())
        if not files:
            continue
        changes.append({"member_key": member_dir.name, "files": len(files)})
        for path in files:
            relative = path.relative_to(patch_files).as_posix()
            updates[f"skills/{member_dir.name}/{relative}"] = path.read_text(encoding="utf-8")
    return updates, changes


def _write_delta(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        yaml.safe_dump(payload, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
        newline="\n",
    )


def aggregate_task(
    task_id: str,
    *,
    root: str | Path,
    bump: str = "patch",
    builtin: bool = False,
) -> dict[str, Any]:
    """收集成员候选文件，创建候选版本并写 delta；无补丁时不建版本。"""
    layout = TaskLayout(Path(root) / task_id)
    snapshot = json.loads(layout.task_json.read_text(encoding="utf-8"))
    ability = snapshot["ability"]
    updates, changes = _member_changes(layout)
    if not updates:
        with TaskStore(layout.task_db) as store:
            store.update_task(task_id, status="rejected", error_code="no_patch")
        return {"task_id": task_id, "status": "no_patch", "changes": []}
    base_root = Path(str(ability["package_root"]))
    result: VersionResult = create_ability_version(
        base_root,
        layout.candidate,
        bump=bump,
        file_updates=updates,
        builtin=builtin,
        lenient=True,
    )
    delta = {
        "task_id": task_id,
        "ability": ability["full_name"],
        "base_version": ability["version"],
        "candidate_version": result.version,
        "candidate_digest": result.digest,
        "member_changes": changes,
        "warnings": list(result.warnings),
    }
    _write_delta(layout.delta_yaml, delta)
    with TaskStore(layout.task_db) as store:
        task = store.get_task(task_id)
        if task.status not in {"running", "aggregating"}:
            raise TaskStateError(f"任务状态不允许聚合: {task.status}")
        store.update_task(
            task_id,
            status="evaluating",
            result_version=result.version,
        )
    return {
        "task_id": task_id,
        "status": "evaluating",
        "version": result.version,
        "digest": result.digest,
        "changes": changes,
        "candidate": str(layout.candidate),
    }
