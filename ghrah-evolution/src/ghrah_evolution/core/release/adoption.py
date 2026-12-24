# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""采纳与回退：只接受评测 decision=adopt，安装走当前 Core 安装器。

当前 ``ghrah.legacy.ability.package`` 只提供 ``prepare_archive`` 与
``install_package``，没有卸载、降级或回退接口；因此 ``rollback_task`` 明确报
不支持且不修改任务状态或已安装版本，避免出现「记录已回退、磁盘仍在」的假回滚。
"""

from __future__ import annotations

import tempfile
import zipfile
from pathlib import Path
from typing import Any

from ghrah.legacy.ability.package.digest import collect_files
from ghrah.legacy.ability.package.installer import (
    install_package as install_prepared_package,
)
from ghrah.legacy.ability.package.installer import prepare_archive
from ghrah.legacy.errors import CoreError

from ghrah_evolution.core.domain.errors import TaskStateError
from ghrah_evolution.core.tasks.store import TaskStore

__all__ = ["adopt_task", "install_package", "rollback_task"]


def _db_path(root: str | Path) -> Path:
    return Path(root) / "evolution.db"


def install_package(
    package_root: str | Path,
    *,
    install_root: str | Path,
) -> dict[str, Any]:
    """把已组装好的候选目录打包进临时 zip，再经当前 Core 安装器安装。

    返回安装事实：全名、版本、安装后的版本根、整树摘要、是否幂等命中。
    """
    package = Path(package_root).expanduser().resolve()
    root = Path(install_root).expanduser().resolve()
    if not package.is_dir():
        raise TaskStateError(f"候选版本目录不存在: {package}")
    with tempfile.TemporaryDirectory(prefix=".evolution-install-") as workspace:
        work = Path(workspace)
        archive = work / "package.zip"
        try:
            files = collect_files(package)
            with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as bundle:
                for relative in files:
                    bundle.write(package / relative, arcname=relative)
            prepared = prepare_archive(archive, work / "unpacked", archive.name)
        except (CoreError, OSError, ValueError) as exc:
            raise TaskStateError(f"候选版本无法准备安装: {exc}") from exc
        if not hasattr(prepared, "lock"):
            raise TaskStateError("候选版本被识别为 MCP 声明，需要工具发现后才能安装")
        try:
            result = install_prepared_package(root, prepared)
        except (CoreError, OSError, ValueError) as exc:
            raise TaskStateError(f"候选版本安装失败: {exc}") from exc
    identity = prepared.definition.identity
    installed_root = (
        root / identity.namespace / (identity.name or identity.namespace) / identity.version
    )
    return {
        "full_name": str(result["full_name"]),
        "version": str(result["version"]),
        "root": str(installed_root),
        "package_digest": str(result["package_digest"]),
        "already_installed": bool(result["already_installed"]),
    }


def adopt_task(
    task_id: str,
    *,
    root: str | Path,
    package_root: str | Path,
    install_root: str | Path,
) -> dict[str, Any]:
    """在评测 decision=adopt 后安装临时包，并记录任务结果版本。"""
    with TaskStore(_db_path(root)) as store:
        try:
            evaluation = store.get_state(task_id, "evaluation")
        except TaskStateError as exc:
            raise TaskStateError("任务缺少 evaluation 阶段状态") from exc
        if evaluation.payload.get("decision") != "adopt":
            raise TaskStateError(f"评测决策不是 adopt: {evaluation.payload.get('decision')!r}")
    installed = install_package(package_root, install_root=install_root)
    with TaskStore(_db_path(root)) as store:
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
    """明确拒绝回退：当前 Core 没有卸载或版本回退接口，任务与安装保持原样。"""
    del install_root
    with TaskStore(_db_path(root)) as store:
        task = store.get_task(task_id)
    if task.result_version is None:
        raise TaskStateError("任务没有已采纳版本")
    raise TaskStateError(
        "当前 Core 未提供能力包卸载或版本回退接口，无法回滚已采纳版本"
        f" {task.result_version}；任务记录与已安装版本保持不变"
    )
