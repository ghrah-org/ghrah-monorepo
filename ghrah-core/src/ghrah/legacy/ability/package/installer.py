"""将已校验的 Ability ZIP 原子安装到 Core 的版本目录。"""

import os
import shutil
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory

import yaml
from ghrah.legacy.ability.package.archive import (
    ArchiveError,
    detect_format,
    extract_package,
)
from ghrah.legacy.ability.package.definition import AbilityDefinition
from ghrah.legacy.ability.package.digest import (
    DIGEST_ALGORITHM,
    collect_files,
    tree_digest,
)
from ghrah.legacy.ability.package.import_mcp import (
    RESERVED,
    McpDeclaration,
    create_mcp_snapshot,
)
from ghrah.legacy.ability.package.import_source import prepare_source
from ghrah.legacy.ability.package.installed_store import is_link
from ghrah.legacy.ability.package.lock import (
    InstallLock,
    InstallSource,
    McpLock,
    lock_filename,
    read_lock,
    write_lock,
)
from ghrah.legacy.ability.package.paths import check_relative_path
from ghrah.legacy.ability.package.sources import (
    PackageVersion,
    _validate_content,
)
from ghrah.legacy.ability.records import (
    AbilityPackage,
    ToolSpec,
)
from ghrah.legacy.errors import CoreError
from ghrah.legacy.persistence.file_lock import file_lock
from mcp.types import Tool


@dataclass(frozen=True, slots=True)
class PreparedPackage:
    """与上传临时目录关联的已核定源码和安装记录。"""

    source: Path
    definition: AbilityDefinition
    lock: InstallLock


def _indexed_files(definition: AbilityDefinition, files: dict[str, str]) -> None:
    expected = {"ability.yaml"}
    for key, operation in definition.operations.items():
        if operation.mcp is not None:
            continue
        if (
            key in RESERVED
            or operation.entry is None
            or operation.entry.path != f"operations/{key}.py"
        ):
            raise ValueError("Operation 键或实现路径无效")
        expected.add(operation.entry.path)
    for skill in definition.skills.values():
        expected.add(check_relative_path(skill.body.path, what="Skill 正文"))
        for resources in (skill.assets, skill.references, skill.scripts):
            expected.update(
                check_relative_path(item.path, what="Skill 资源") for item in resources.values()
            )
    if not expected <= files.keys():
        raise ValueError("包缺少定义中声明的文件")
    for path in files.keys() - expected:
        top, _, rest = path.partition("/")
        if path.lower().endswith(".lock.yaml") or top in {
            "skills",
            "skill",
            "SKILL.md",
            "references",
            "assets",
            "scripts",
        }:
            raise ValueError("包包含额外的技能文件或安装记录")
        if top == "operations" and not (
            rest.startswith("_") and rest.endswith(".py") and "/" not in rest
        ):
            raise ValueError("包包含未声明的 Operation 文件")


def _prepare(source: Path, definition: AbilityDefinition, filename: str) -> PreparedPackage:
    identity = definition.identity
    files = collect_files(source)
    _indexed_files(definition, files)
    specs = [
        ToolSpec(key, op.description, op.input_schema)
        for key, op in definition.operations.items()
        if op.expose
    ]
    specs.extend(ToolSpec(key, skill.description) for key, skill in definition.skills.items())
    if specs:
        AbilityPackage(identity.full_name, identity.version, tuple(specs))
    digest = tree_digest(files)
    _validate_content(
        PackageVersion(
            identity.full_name,
            identity.namespace,
            identity.name,
            identity.version,
            "installed",
            source,
            "ok",
            definition=definition,
            files=files,
            digest=digest,
        )
    )
    timestamp = datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")
    mcp = definition.origin == "mcp"
    lock = InstallLock(
        package_digest=digest,
        digest_algorithm=DIGEST_ALGORITHM,
        installed_at=timestamp,
        source=InstallSource("mcp" if mcp else "archive", filename),
        files=files,
        mcp=McpLock(timestamp, False) if mcp else None,
    )
    return PreparedPackage(source, definition, lock)


_INVALID_SOURCE = (OSError, ValueError, TypeError, SyntaxError, RecursionError, yaml.YAMLError)


def prepare_archive(
    archive: Path, unpacked: Path, filename: str
) -> PreparedPackage | McpDeclaration:
    """校验 ZIP 并准备源码安装，或返回待发现的 MCP 声明。"""
    try:
        kind = detect_format(archive, name=filename)
        prepared = prepare_source(extract_package(archive, unpacked, format=kind), filename)
        if isinstance(prepared, McpDeclaration):
            return prepared
        source, definition = prepared
        if definition.identity.namespace in {"ghrah", "mcp"}:
            raise ValueError("用户导入不能占用发行版或 MCP 保留命名空间")
        return _prepare(source, definition, filename)
    except ArchiveError as exc:
        code = "UNSUPPORTED_ARCHIVE" if exc.code == "unsupported_format" else "INVALID_PACKAGE"
        raise CoreError(code, str(exc)) from exc
    except _INVALID_SOURCE as exc:
        raise CoreError("INVALID_PACKAGE", "压缩包内容或能力定义无效") from exc


def prepare_mcp(declaration: McpDeclaration, tools: list[Tool]) -> PreparedPackage:
    """将可信部署端点返回的工具快照准备为普通版本。"""
    try:
        definition = create_mcp_snapshot(declaration, tools)
        return _prepare(declaration.source, definition, declaration.filename)
    except _INVALID_SOURCE as exc:
        raise CoreError("INVALID_PACKAGE", "MCP 工具契约无效") from exc


def _directory(parent: Path) -> None:
    if is_link(parent):
        raise CoreError("CONFLICT", "安装存储目录是链接")
    parent.mkdir(exist_ok=True)


def install_package(root: Path, package: PreparedPackage) -> dict:
    """同版本同摘要幂等，不同内容或损坏目标保留原样。"""
    identity, lock = package.definition.identity, package.lock
    version = identity.version
    namespace = root / identity.namespace
    slot = namespace / (identity.name or identity.namespace)
    if is_link(root):
        raise CoreError("CONFLICT", "安装根是链接")
    root.mkdir(parents=True, exist_ok=True)
    _directory(namespace)
    _directory(slot)
    target, record = slot / version, slot / lock_filename(version)
    with file_lock(slot / ".install", blocking=True, nofollow=True):
        already = _publish(target, record, package)
    return {
        "full_name": identity.full_name,
        "version": version,
        "package_digest": lock.package_digest,
        "already_installed": already,
    }


def _publish(target: Path, record: Path, package: PreparedPackage) -> bool:
    if is_link(target) or is_link(record):
        raise CoreError("CONFLICT", "目标版本或安装记录是链接")
    if target.exists() or record.exists():
        try:
            existing = read_lock(record)
            same = existing.package_digest == package.lock.package_digest
            if target.exists() and same and existing.files == collect_files(target):
                return True
        except OSError, ValueError:
            same = False
        if target.exists() or not same:
            raise CoreError("CONFLICT", "同版本已安装或已有安装记录")
        # 上一次写入安装记录后进程退出。同摘要重试可以完成安装。
    with TemporaryDirectory(prefix=".tmp-", dir=target.parent) as work:
        staged = Path(work) / "package"
        shutil.copytree(package.source, staged)
        if collect_files(staged) != package.lock.files:
            raise CoreError("INVALID_PACKAGE", "复制后校验失败")
        write_lock(record, package.lock)
        try:
            os.rename(staged, target)
        finally:
            if not target.exists():
                record.unlink(missing_ok=True)
    return False
