# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""Evolution 侧按调用方传入的 ability 描述核验包内容与完整性。

创建任务时，调用方把 Core 能力目录里选中的版本描述随请求一起传入：身份、
绝对包根、包摘要和文件清单。这里只按描述核验磁盘内容，不扫描、不搜索任何
能力根目录；``ghrah_evolution.service`` 按原名重新导出原有 monkeypatch 接缝。
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from ghrah_evolution.core.domain.models import AbilityBase, MemberBase

__all__ = [
    "AbilitySelection",
    "_ability_base",
    "_check_report",
    "_file_digest",
    "_files_digest",
    "_resolve_member_path",
    "_tree_digest",
    "load_selected_ability",
]

_MANIFEST = "ability.yaml"
_SHA256 = re.compile(r"^sha256:[0-9a-f]{64}$")


@dataclass(frozen=True, slots=True)
class AbilitySelection:
    """创建任务请求携带的已选 ability 版本描述（来自 Core 能力目录）。"""

    full_name: str
    version: str
    package_root: str
    package_digest: str
    files: Mapping[str, str]


def _file_digest(path: Path) -> str:
    return "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()


def _files_digest(files: Mapping[str, str]) -> str:
    """按 Core 的 sha256-tree-v1 规则计算清单摘要，不触碰磁盘。"""
    digest = hashlib.sha256()
    for relative in sorted(files):
        digest.update(f"file\0{relative}\0{files[relative]}\n".encode())
    return "sha256:" + digest.hexdigest()


def _tree_digest(root: Path) -> str:
    """显式路径创建的兼容摘要：按目录实际文件计算 sha256-tree-v1。"""
    digest = hashlib.sha256()
    for path in sorted(item for item in root.rglob("*") if item.is_file()):
        if ".git" in path.parts or "__pycache__" in path.parts:
            continue
        relative = path.relative_to(root).as_posix()
        digest.update(f"file\0{relative}\0{_file_digest(path)}\n".encode())
    return "sha256:" + digest.hexdigest()


def _declared_path(root: Path, relative: str) -> Path:
    """把清单里的相对路径落到包根内；拒绝绝对路径、上级目录与分隔符混用。"""
    if not relative or relative.startswith("/") or "\\" in relative:
        raise ValueError(f"ability 文件清单路径非法: {relative!r}")
    parts = relative.split("/")
    if any(part in ("", ".", "..") or ":" in part for part in parts):
        raise ValueError(f"ability 文件清单路径非法: {relative!r}")
    target = root.joinpath(*parts)
    if not target.resolve().is_relative_to(root):
        raise ValueError(f"ability 文件清单路径越出包根: {relative}")
    return target


def _verified_root(selection: AbilitySelection) -> Path:
    """核验调用方声明的绝对包根、package_digest 与文件清单，返回解析后的包根。"""
    raw_root = selection.package_root
    if not isinstance(raw_root, str) or not raw_root or not Path(raw_root).is_absolute():
        raise ValueError("ability package_root 必须是绝对路径")
    root = Path(raw_root).resolve()
    if not root.is_dir():
        raise ValueError(f"ability package_root 不存在: {raw_root}")
    files = selection.files
    if not isinstance(files, Mapping) or not files:
        raise ValueError("ability files 不能为空")
    for relative, expected in files.items():
        if not isinstance(relative, str) or not isinstance(expected, str):
            raise ValueError("ability files 必须是相对路径到 sha256 的映射")
        if not _SHA256.match(expected):
            raise ValueError(f"ability 文件摘要格式非法: {relative}")
        _declared_path(root, relative)
    if _MANIFEST not in files:
        raise ValueError("ability 文件清单缺少 ability.yaml")
    if _files_digest(files) != selection.package_digest:
        raise ValueError("ability package_digest 与文件清单不一致")
    for relative, expected in files.items():
        path = _declared_path(root, relative)
        if not path.is_file():
            raise ValueError(f"ability 包成员文件缺失: {relative}")
        if _file_digest(path) != expected:
            raise ValueError(f"ability 文件摘要不一致: {relative}")
    return root


def _resolve_member_path(package_root: Path, relative: str) -> Path | None:
    """manifest 里的 path 可能是相对安装根，也可能是包根；取能落盘的后缀。"""
    parts = Path(relative).parts
    for start in range(len(parts)):
        candidate = package_root.joinpath(*parts[start:])
        if candidate.is_file():
            return candidate
    return None


def _ability_base(package_root: Path, *, digest: str | None = None) -> AbilityBase:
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
        digest=digest if digest is not None else _tree_digest(package_root),
        package_root=package_root.resolve(),
        members=tuple(members),
    )


def load_selected_ability(selection: AbilitySelection) -> tuple[AbilityBase, dict[str, Any]]:
    """按请求携带的 ability 描述构造任务输入并完成完整性检查。

    身份与版本必须与包内 manifest 一致；package_digest 必须等于文件清单按
    Core 规则算出的摘要，且清单中每个文件在磁盘上的内容必须与声明的摘要一致。
    """
    if not isinstance(selection, AbilitySelection):
        raise ValueError("ability 必须是包含完整版本信息的对象")
    root = _verified_root(selection)
    ability = _ability_base(root, digest=selection.package_digest)
    if ability.full_name != selection.full_name:
        raise ValueError(
            f"ability 解析不一致: 选择 {selection.full_name}，包内 {ability.full_name}"
        )
    if ability.version != selection.version:
        raise ValueError(f"ability 版本不一致: 选择 {selection.version}，包内 {ability.version}")
    report = _check_report(root, ability)
    return ability, report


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
