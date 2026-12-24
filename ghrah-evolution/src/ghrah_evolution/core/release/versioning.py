# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""版本创建：复制基线、施加成员文件、按当前 Core 生成器重建定义并计算整树摘要。

候选 ``ability.yaml`` 不自行拼接成员记录：先替换基线版本号并交给
``ghrah.legacy.ability.package.import_source.prepare_source`` 按磁盘内容重建
v2 成员列表，再由其内部的 ``parse_definition`` 自检。整树摘要统一使用
``ghrah.legacy.ability.package.digest``。
"""

from __future__ import annotations

import os
import shutil
import time
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from uuid import uuid4

import yaml
from ghrah.legacy.ability.package.digest import collect_files, tree_digest
from ghrah.legacy.ability.package.import_source import prepare_source
from ghrah.legacy.ability.package.yaml_input import load_yaml

from ghrah_evolution.core.domain.errors import EvolutionError

__all__ = [
    "BuildError",
    "VersionResult",
    "bump_version",
    "create_ability_version",
    "tree_digest_for",
]

_RESERVED_NAMESPACES = {"ghrah", "mcp"}
_HEADER_ONLY_KEYS = {"members", "operations", "skills"}


class BuildError(EvolutionError):
    """候选版本无法从基线生成（定义无效、路径越界或版本号不可递增）。"""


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


def _bumped_header(raw: str, *, bump: str, source: str) -> tuple[dict[str, object], str]:
    """读取基线头段并递增版本号；成员列表交给生成器按磁盘重建。"""
    try:
        data = load_yaml(raw)
    except yaml.YAMLError as exc:
        raise BuildError(f"基线 ability.yaml 不是合法 YAML: {source}: {exc}") from exc
    if not isinstance(data, dict):
        raise BuildError(f"基线 ability.yaml 不是映射: {source}")
    if data.get("origin") == "mcp":
        raise BuildError(f"MCP 源包不支持生成演化候选版本: {source}")
    identity = data.get("identity")
    if not isinstance(identity, dict):
        raise BuildError(f"基线 ability.yaml 缺少 identity: {source}")
    namespace = identity.get("namespace")
    if not isinstance(namespace, str) or not namespace:
        raise BuildError(f"基线 ability.yaml 的 identity.namespace 无效: {source}")
    if namespace in _RESERVED_NAMESPACES:
        raise BuildError(f"保留命名空间 {namespace!r} 的包不支持生成演化候选版本: {source}")
    version = identity.get("version")
    if not isinstance(version, str):
        raise BuildError(f"基线 ability.yaml 的 identity.version 无效: {source}")
    new_version = bump_version(version, bump=bump)
    header = {key: value for key, value in data.items() if key not in _HEADER_ONLY_KEYS}
    header["identity"] = {**identity, "version": new_version}
    return header, new_version


def create_ability_version(
    base_root: str | Path,
    candidate_root: str | Path,
    *,
    bump: str = "patch",
    file_updates: dict[str, str | bytes] | None = None,
    removed_files: list[str] | None = None,
) -> VersionResult:
    """从基线复制出候选版本，施加成员文件后按当前 Core 生成器重建 ``ability.yaml``。

    基线只读取头段；成员列表由生成器按候选目录中的 ``skills/`` 与
    ``operations/`` 重新发现，因此删除成员文件会同步从成员列表移除。
    """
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
        header, new_version = _bumped_header(raw, bump=bump, source=str(base / "ability.yaml"))
        # 只写头段，让当前 Core 的生成器按候选目录内容重建 v2 成员列表并 re-parse 自检。
        (temp / "ability.yaml").write_text(
            yaml.safe_dump(header, allow_unicode=True, sort_keys=False),
            encoding="utf-8",
            newline="\n",
        )
        new_identity = header["identity"]
        if not isinstance(new_identity, dict):
            raise BuildError("基线 ability.yaml 的 identity 无效")
        namespace = str(new_identity["namespace"])
        name = new_identity.get("name") or namespace
        archive_name = f"{namespace}.{name}-{new_version}.zip"
        try:
            prepared = prepare_source(temp, archive_name)
        except yaml.YAMLError as exc:
            raise BuildError(f"候选定义不是合法 YAML: {exc}") from exc
        if not isinstance(prepared, tuple):
            raise BuildError("候选定义被识别为 MCP 声明，不能作为普通版本生成")
        root, definition = prepared
        if definition.identity.version != new_version:
            raise BuildError(
                f"候选版本号不一致: 期望 {new_version!r}，实际 {definition.identity.version!r}"
            )
        digest = tree_digest(collect_files(root))
        _replace_directory(temp, candidate)
        return VersionResult(
            root=candidate,
            version=definition.identity.version,
            digest=digest,
            warnings=(),
        )
    except OSError:
        if temp.exists():
            shutil.rmtree(temp, ignore_errors=True)
        raise
    except Exception:
        if temp.exists():
            shutil.rmtree(temp, ignore_errors=True)
        raise
