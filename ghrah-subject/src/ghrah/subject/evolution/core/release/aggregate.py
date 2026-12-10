# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""聚合：把成员候选文件合成一个完整候选版本。

版本创建调用 ``ghrah.subject.evolution.core.release.versioning``；本模块只负责收集成员产物、
写 delta 摘要与推进任务状态。
"""

from __future__ import annotations

import tempfile
from pathlib import Path
from typing import Any

from ghrah.subject.evolution.core.release.versioning import (
    create_ability_version,
    tree_digest_for,
)

__all__ = ["build_release_stage"]


def build_release_stage(
    task_id: str,
    *,
    context: dict[str, Any],
    synthesis: dict[str, Any],
    bump: str = "patch",
    builtin: bool = False,
) -> tuple[dict[str, Any], Path | None]:
    """由 ``synthesis.changed_files`` 组装临时包并返回 aggregate payload。

    临时包只用于后续校验和安装，不写入任务目录；payload 不保存路径。
    """
    del task_id
    ability = context["ability"]
    base_root = Path(str(ability["package_root"]))
    updates: dict[str, str] = {}
    removed: list[str] = []
    changed_members: list[dict[str, Any]] = []
    for member in synthesis.get("members", []):
        key = str(member.get("member_key"))
        changed = member.get("changed_files") or {}
        if not changed and not member.get("removed_files"):
            continue
        for relative, content in changed.items():
            updates[f"skills/{key}/{relative}"] = str(content)
        removed.extend(f"skills/{key}/{relative}" for relative in member.get("removed_files", []))
        changed_members.append(
            {
                "member_key": key,
                "files_changed": sorted(changed),
                "files_added": sorted(changed),
                "files_removed": sorted(member.get("removed_files", [])),
                "patch_changes": int(member.get("patch_changes") or 0),
            }
        )
    if not updates and not removed:
        return (
            {
                "schema_version": 2,
                "status": "no_patch",
                "ability": {
                    "full_name": ability["full_name"],
                    "base_version": ability["version"],
                    "new_version": ability["version"],
                    "package_digest": ability["digest"],
                },
                "members": [],
                "warnings": [],
            },
            None,
        )
    parent = Path(tempfile.mkdtemp(prefix=".evolution-build-"))
    package = parent / "package"
    result = create_ability_version(
        base_root,
        package,
        bump=bump,
        file_updates=updates,
        removed_files=removed,
        builtin=builtin,
        lenient=True,
    )
    for member in changed_members:
        key = str(member["member_key"])
        member_root = package / "skills" / key
        member["member_digest"] = tree_digest_for(member_root)
    return (
        {
            "schema_version": 2,
            "status": "ready",
            "ability": {
                "full_name": ability["full_name"],
                "base_version": ability["version"],
                "new_version": result.version,
                "package_digest": result.digest,
            },
            "members": changed_members,
            "warnings": list(result.warnings),
        },
        package,
    )
