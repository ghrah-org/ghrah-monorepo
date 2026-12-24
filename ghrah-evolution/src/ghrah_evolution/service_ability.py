# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""Subject 侧能力包解析与完整性检查。

这些函数只读磁盘上的 ``ability.yaml`` 与成员文件，不访问任务库；
``ghrah_evolution.service`` 按原名重新导出，原有 monkeypatch 接缝不变。
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

import yaml

from ghrah_evolution.core.domain.models import AbilityBase, MemberBase


def _file_digest(path: Path) -> str:
    return "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()


def _tree_digest(root: Path) -> str:
    """与 platform 的 sha256-tree-v1 同构的本地副本；Subject 不 import Core。"""
    digest = hashlib.sha256()
    for path in sorted(item for item in root.rglob("*") if item.is_file()):
        if ".git" in path.parts or "__pycache__" in path.parts:
            continue
        relative = path.relative_to(root).as_posix()
        digest.update(f"file\0{relative}\0{_file_digest(path)}\n".encode())
    return "sha256:" + digest.hexdigest()


def _resolve_member_path(package_root: Path, relative: str) -> Path | None:
    """manifest 里的 path 可能是相对安装根，也可能是包根；取能落盘的后缀。"""
    parts = Path(relative).parts
    for start in range(len(parts)):
        candidate = package_root.joinpath(*parts[start:])
        if candidate.is_file():
            return candidate
    return None


def _ability_base(package_root: Path) -> AbilityBase:
    definition_path = package_root / "ability.yaml"
    if not definition_path.is_file():
        raise ValueError(f"ability.yaml 不存在: {definition_path}")
    manifest = yaml.safe_load(definition_path.read_text(encoding="utf-8"))
    if not isinstance(manifest, dict):
        raise ValueError("ability.yaml 不是映射")
    identity = manifest.get("identity")
    if not isinstance(identity, dict):
        raise ValueError("ability.yaml 缺少 identity")
    namespace = str(identity.get("namespace", ""))
    name = str(identity.get("name", ""))
    version = str(identity.get("version", ""))
    if not namespace or not name or not version:
        raise ValueError("ability identity 不完整")
    members: list[MemberBase] = []
    for item in manifest.get("members", []):
        if not isinstance(item, dict):
            continue
        member = str(item.get("member") or "")
        key = member.split(".")[-1] if member else str(item.get("name") or "")
        if not key:
            continue
        data = item.get("data") if isinstance(item.get("data"), dict) else {}
        relative = data.get("path") if isinstance(data.get("path"), str) else None
        path = _resolve_member_path(package_root, relative) if relative else None
        sha = _file_digest(path) if path is not None else "sha256:" + "0" * 64
        members.append(MemberBase(key=key, type=str(item.get("type") or "unknown"), sha256=sha))
    return AbilityBase(
        full_name=f"{namespace}.{name}",
        version=version,
        digest=_tree_digest(package_root),
        package_root=package_root.resolve(),
        members=tuple(members),
    )


def _check_report(package_root: Path, ability: AbilityBase) -> dict[str, Any]:
    """Subject 侧真实完整性检查：manifest、成员文件、路径与摘要。"""
    definition_path = package_root / "ability.yaml"
    manifest = yaml.safe_load(definition_path.read_text(encoding="utf-8"))
    if not isinstance(manifest, dict):
        raise ValueError("ability.yaml 不是映射")
    missing: list[str] = []
    checked = 0
    for item in manifest.get("members", []):
        if not isinstance(item, dict):
            continue
        data = item.get("data") if isinstance(item.get("data"), dict) else {}
        relative = data.get("path")
        if not isinstance(relative, str) or not relative:
            continue
        checked += 1
        if _resolve_member_path(package_root, relative) is None:
            missing.append(relative)
    if missing:
        raise ValueError(f"ability 包成员文件缺失: {', '.join(missing)}")
    zero_members = [member.key for member in ability.members if member.sha256.endswith("0" * 64)]
    if zero_members:
        raise ValueError(f"ability 成员缺少可读文件: {', '.join(zero_members)}")
    return {
        "check_id": "subject.ability-integrity/v1",
        "sha256": ability.digest,
        "admissible_for_evolution": True,
        "verdict": "admit",
        "warnings": [],
        "checked_members": checked,
    }
