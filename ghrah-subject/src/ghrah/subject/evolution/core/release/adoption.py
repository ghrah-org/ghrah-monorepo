# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""采纳与回退：只接受评测 decision=adopt，安装走既有 installer。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from ghrah.ability.package.installer import AbilityInstaller

from ghrah.subject.evolution.core.domain.errors import TaskStateError
from ghrah.subject.evolution.core.tasks.store import TaskStore

__all__ = ["adopt_task", "install_package", "rollback_task"]


def _store(root: str | Path) -> TaskStore:
    return TaskStore(Path(root) / "evolution.db")


def install_package(
    package_root: str | Path,
    *,
    install_root: str | Path,
) -> dict[str, Any]:
    """把已组装好的临时包安装到目标存储，返回安装事实。"""
    installer = AbilityInstaller(Path(install_root))
    installed = installer.install(Path(package_root))
    return {
        "full_name": installed.full_name,
        "version": installed.version,
        "root": str(installed.root),
        "package_digest": installed.package_digest,
        "already_installed": installed.already_installed,
    }


def adopt_task(
    task_id: str,
    *,
    root: str | Path,
    package_root: str | Path,
    install_root: str | Path,
) -> dict[str, Any]:
    """在评测 decision=adopt 后安装临时包，并记录任务结果版本。"""
    store = _store(root)
    try:
        evaluation = store.get_state(task_id, "evaluation")
    except TaskStateError as exc:
        raise TaskStateError("任务缺少 evaluation 阶段状态") from exc
    if evaluation.payload.get("decision") != "adopt":
        raise TaskStateError(f"评测决策不是 adopt: {evaluation.payload.get('decision')!r}")
    installed = install_package(package_root, install_root=install_root)
    store.update_task(
        task_id,
        status="done",
        result_version=str(installed["version"]),
    )
    return {"task_id": task_id, **installed}


def rollback_task(
    task_id: str,
    *,
    root: str | Path,
    install_root: str | Path,
) -> dict[str, Any]:
    """卸载已采纳版本；基线版本目录不动。"""
    store = _store(root)
    task = store.get_task(task_id)
    if task.result_version is None:
        raise TaskStateError("任务没有已采纳版本")
    context = store.get_context(task_id)
    full_name = str(context.context["ability"]["full_name"])
    installer = AbilityInstaller(Path(install_root))
    removed = installer.uninstall(full_name, task.result_version, confirm=True)
    store.update_task(
        task_id,
        status="rejected",
        result_version=None,
        error_code="rolled_back",
    )
    return {
        "task_id": task_id,
        "full_name": full_name,
        "version": task.result_version,
        "removed": [item.version for item in removed.removed],
    }
