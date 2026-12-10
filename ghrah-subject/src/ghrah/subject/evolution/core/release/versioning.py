# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""版本创建：复制基线、施加成员文件、重生成索引、计算整树摘要。

该工具随 Evolution 代码一起位于 Subject；演化任务在候选聚合阶段调用本模块。
"""

from __future__ import annotations

import os
import shutil
import time
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from uuid import uuid4

from ghrah.ability.package.digest import collect_files, tree_digest
from ghrah.ability.package.generate import (
    BuildError,
    header_from_text,
    render_document,
    write_definition,
)

__all__ = ["VersionResult", "bump_version", "create_ability_version", "tree_digest_for"]


def tree_digest_for(root: Path) -> str:
    """计算目录整树摘要；空目录返回空串。"""
    return tree_digest(collect_files(root)) if root.is_dir() else ""


@dataclass(frozen=True, slots=True)
class VersionResult:
    """候选版本创建结果。"""

    root: Path
    version: str
    digest: str
    warnings: tuple[str, ...]


def bump_version(version: str, *, bump: str = "patch") -> str:
    """只接受 SemVer core 三段；unknown bump 即拒绝。"""
    parts = version.split(".")
    if len(parts) != 3 or not all(part.isdigit() and str(int(part)) == part for part in parts):
        raise BuildError(f"version 不是 SemVer core 三段: {version!r}")
    major, minor, patch = (int(part) for part in parts)
    if bump == "patch":
        patch += 1
    elif bump == "minor":
        minor += 1
        patch = 0
    elif bump == "major":
        major += 1
        minor = 0
        patch = 0
    else:
        raise BuildError(f"未知版本递增: {bump!r}")
    return f"{major}.{minor}.{patch}"


def _safe_relative(file: str) -> str:
    path = PurePosixPath(file.replace("\\", "/"))
    if path.is_absolute() or not path.parts or any(part in {"..", ""} for part in path.parts):
        raise BuildError(f"候选文件路径非法: {file!r}")
    return path.as_posix()


def _replace_directory(source: str | Path, target: str | Path, *, attempts: int = 5) -> None:
    """把临时目录原子改名为候选目录；Windows 上短暂占用时重试。

    Windows 的目录改名依赖 MoveFileEx；杀毒软件、索引器或调试器在刚写完文件后可能仍持有
    目录句柄，导致 ``PermissionError: [WinError 5]``。这类占用通常是瞬时的，重试几次即可。
    """
    for attempt in range(1, attempts + 1):
        try:
            os.replace(source, target)
            return
        except PermissionError:
            if attempt == attempts:
                raise
            # 0.2s、0.4s、0.8s、1.6s：给扫描/索引进程留出释放句柄的时间。
            time.sleep(0.2 * (2 ** (attempt - 1)))


def create_ability_version(
    base_root: str | Path,
    candidate_root: str | Path,
    *,
    bump: str = "patch",
    file_updates: dict[str, str | bytes] | None = None,
    removed_files: list[str] | None = None,
    builtin: bool = False,
    lenient: bool = False,
) -> VersionResult:
    """从基线复制出候选版本，施加成员文件后重生成 ``ability.yaml``。"""
    base = Path(base_root).expanduser().resolve()
    candidate = Path(candidate_root).expanduser().resolve()
    if not (base / "ability.yaml").is_file():
        raise BuildError(f"基线缺少 ability.yaml: {base}")
    if candidate.exists():
        raise FileExistsError(f"候选版本目录已存在: {candidate}")
    candidate.parent.mkdir(parents=True, exist_ok=True)
    temp = candidate.parent / f".{candidate.name}.tmp-{uuid4().hex}"
    try:
        shutil.copytree(
            base,
            temp,
            ignore=shutil.ignore_patterns(".git", "__pycache__", ".pytest_cache", "*.pyc"),
        )
        for relative, content in (file_updates or {}).items():
            path = temp / _safe_relative(relative)
            path.parent.mkdir(parents=True, exist_ok=True)
            if isinstance(content, bytes):
                path.write_bytes(content)
            else:
                path.write_text(content, encoding="utf-8", newline="\n")
        for relative in removed_files or []:
            path = temp / _safe_relative(relative)
            if path.is_file():
                path.unlink()
        raw = (base / "ability.yaml").read_text(encoding="utf-8")
        header = header_from_text(raw, builtin=builtin)
        header = dict(header)
        header.pop("members", None)
        identity = dict(header["identity"])
        identity["version"] = bump_version(str(identity["version"]), bump=bump)
        header["identity"] = identity
        rendered, _members, warnings = render_document(
            temp, header, builtin=builtin, lenient=lenient
        )
        write_definition(temp, rendered)
        digest = tree_digest(collect_files(temp))
        _replace_directory(temp, candidate)
        return VersionResult(
            root=candidate,
            version=str(identity["version"]),
            digest=digest,
            warnings=tuple(warnings),
        )
    except OSError:
        if temp.exists():
            shutil.rmtree(temp, ignore_errors=True)
        raise
    except Exception:
        if temp.exists():
            shutil.rmtree(temp, ignore_errors=True)
        raise
