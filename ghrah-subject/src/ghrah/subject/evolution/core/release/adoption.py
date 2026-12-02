# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""采纳与回退：只接受评测 decision=adopt，安装走既有 installer。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import yaml
from ghrah.ability.package.installer import AbilityInstaller

from ghrah.subject.evolution.core.domain.errors import TaskStateError
from ghrah.subject.evolution.core.domain.layout import TaskLayout
from ghrah.subject.evolution.core.tasks.store import TaskStore

__all__ = ["adopt_task", "rollback_task"]


def _evaluation(layout: TaskLayout) -> dict[str, Any]:
    if not layout.evaluation_yaml.is_file():
        raise TaskStateError("评测文件不存在")
    payload = yaml.safe_load(layout.evaluation_yaml.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise TaskStateError("评测文件不是映射")
    return payload


def adopt_task(
    task_id: str,
    *,
    root: str | Path,
    install_root: str | Path,
) -> dict[str, Any]:
    """把候选版本安装到目标存储；非 adopt 决策拒绝。"""
    layout = TaskLayout(Path(root) / task_id)
    evaluation = _evaluation(layout)
    if evaluation.get("decision") != "adopt":
        raise TaskStateError(f"评测决策不是 adopt: {evaluation.get('decision')!r}")
    if not layout.candidate.is_dir():
        raise TaskStateError(f"候选版本不存在: {layout.candidate}")
    installer = AbilityInstaller(install_root)
    installed = installer.install(layout.candidate)
    payload = {
        "task_id": task_id,
        "full_name": installed.full_name,
        "version": installed.version,
        "root": str(installed.root),
        "package_digest": installed.package_digest,
        "already_installed": installed.already_installed,
    }
    (layout.root / "adoption.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    with TaskStore(layout.task_db) as store:
        store.update_task(
            task_id,
            status="done",
            result_version=installed.version,
        )
    return payload


def rollback_task(
    task_id: str,
    *,
    root: str | Path,
    install_root: str | Path,
) -> dict[str, Any]:
    """卸载已采纳版本；基线版本目录不动。"""
    layout = TaskLayout(Path(root) / task_id)
    with TaskStore(layout.task_db) as store:
        task = store.get_task(task_id)
    if task.result_version is None:
        raise TaskStateError("任务没有已采纳版本")
    installer = AbilityInstaller(install_root)
    removed = installer.uninstall(task.ability_full_name, task.result_version, confirm=True)
    payload = {
        "task_id": task_id,
        "full_name": task.ability_full_name,
        "version": task.result_version,
        "removed": [item.version for item in removed.removed],
    }
    with TaskStore(layout.task_db) as store:
        store.update_task(
            task_id,
            status="rejected",
            result_version=None,
            error_code="rolled_back",
        )
    return payload
