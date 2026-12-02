# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""候选版本 T1 完整性校验。

重放引擎未接入时，这一层提供不依赖模型的真实证据：候选包可解析、成员文件存在、
路径不越界、文本文件可读、版本可识别。它只负责拒绝结构坏掉的候选，不伪造
行为分数；行为评测仍由 replay 端口或人工完成。
"""

from __future__ import annotations

import hashlib
from pathlib import Path, PurePosixPath
from typing import Any

import yaml

__all__ = ["verify_candidate"]

_MAX_TEXT_BYTES = 2 << 20


def _file_digest(path: Path) -> str:
    return "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()


def _tree_digest(root: Path) -> str:
    digest = hashlib.sha256()
    for path in sorted(item for item in root.rglob("*") if item.is_file()):
        relative = path.relative_to(root).as_posix()
        digest.update(f"file\0{relative}\0{_file_digest(path)}\n".encode())
    return "sha256:" + digest.hexdigest()


def _check_path(relative: str) -> str | None:
    path = PurePosixPath(relative.replace("\\", "/"))
    if path.is_absolute() or not path.parts:
        return "路径必须是相对路径"
    if any(part in {"..", ""} for part in path.parts):
        return "路径包含越界片段"
    return None


def _resolve_member_path(root: Path, relative: str) -> Path | None:
    parts = PurePosixPath(relative.replace("\\", "/")).parts
    for start in range(len(parts)):
        candidate = root.joinpath(*parts[start:])
        if candidate.is_file():
            return candidate
    return None


def verify_candidate(
    candidate_root: str | Path,
    *,
    baseline_root: str | Path | None = None,
) -> dict[str, Any]:
    """返回 T1 检查结果；``ok=False`` 时候选不能进入评测采纳。"""
    root = Path(candidate_root)
    checks: list[dict[str, Any]] = []
    violations: list[str] = []

    def add(check_id: str, ok: bool, detail: str) -> None:
        checks.append({"id": check_id, "ok": ok, "detail": detail})
        if not ok:
            violations.append(f"{check_id}: {detail}")

    manifest_path = root / "ability.yaml"
    manifest: dict[str, Any] = {}
    if not manifest_path.is_file():
        add("manifest", False, "ability.yaml 不存在")
    else:
        try:
            loaded = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
        except (OSError, yaml.YAMLError) as exc:
            add("manifest", False, f"ability.yaml 不可读: {exc}")
        else:
            if isinstance(loaded, dict):
                manifest = loaded
                add("manifest", True, "ability.yaml 可解析")
            else:
                add("manifest", False, "ability.yaml 不是映射")

    identity = manifest.get("identity") if isinstance(manifest, dict) else None
    version = identity.get("version") if isinstance(identity, dict) else None
    add("identity", isinstance(version, str) and bool(version), f"version={version!r}")

    members = manifest.get("members") if isinstance(manifest, dict) else None
    members = members if isinstance(members, list) else []
    add("members", bool(members), f"members={len(members)}")
    for item in members:
        if not isinstance(item, dict):
            continue
        data = item.get("data") if isinstance(item.get("data"), dict) else {}
        relative = data.get("path")
        if not isinstance(relative, str) or not relative:
            continue
        problem = _check_path(relative)
        if problem:
            add("member_path", False, f"{relative}: {problem}")
            continue
        target = _resolve_member_path(root, relative)
        add("member_file", target is not None, f"{relative}")
        if target is not None and target.stat().st_size <= _MAX_TEXT_BYTES:
            try:
                target.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                # 二进制资产允许存在，只跳过文本可读性检查。
                continue

    if baseline_root is not None:
        baseline = Path(baseline_root)
        base_manifest = baseline / "ability.yaml"
        base_version = None
        if base_manifest.is_file():
            try:
                payload = yaml.safe_load(base_manifest.read_text(encoding="utf-8"))
            except OSError, yaml.YAMLError:
                payload = None
            if isinstance(payload, dict):
                base_identity = payload.get("identity")
                if isinstance(base_identity, dict):
                    base_version = base_identity.get("version")
        add(
            "version_bump",
            bool(version) and bool(base_version) and str(version) != str(base_version),
            f"baseline={base_version!r} candidate={version!r}",
        )

    return {
        "ok": not violations,
        "checks": checks,
        "violations": violations,
        "digest": _tree_digest(root) if root.is_dir() else None,
    }
