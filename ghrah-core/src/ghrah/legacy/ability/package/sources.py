"""捕获发行版随附的内核件和 v0.2 安装目录中的版本。"""

import hashlib
import os
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Literal

import yaml
from ghrah.builtin_abilities import BUILTIN_ROOT
from ghrah.legacy.ability.package.definition import (
    AbilityDefinition,
    parse_definition,
)
from ghrah.legacy.ability.package.digest import (
    collect_files,
    tree_digest,
)
from ghrah.legacy.ability.package.installed_store import (
    InstalledStore,
    InstalledVersion,
    is_link,
)
from ghrah.legacy.ability.package.paths import check_relative_path
from ghrah.legacy.ability.package.schema_fields import DEFINITION_FILE_NAME
from ghrah.legacy.ability.records import ToolRef


@dataclass(frozen=True, slots=True)
class PackageVersion:
    """同一版本的来源、定义、内容摘要和捕获结果。"""

    full_name: str
    namespace: str
    name: str | None
    version: str
    origin: Literal["builtin", "installed", "component"]
    root: Path | None
    lock_state: str
    problem: str | None = None
    definition: AbilityDefinition | None = None
    files: dict[str, str] | None = None
    digest: str | None = None

    def read(self, relative: str) -> bytes:
        """按捕获摘要读取一个包内文件。"""
        path = check_relative_path(relative, what="能力包文件")
        expected = (self.files or {}).get(path)
        if not expected:
            raise ValueError("能力包文件未登记")
        target = self.root
        if target is None or is_link(target):
            raise ValueError("能力包目录不可用")
        for segment in path.split("/"):
            target = target / segment
            if is_link(target):
                raise ValueError("能力包文件不可用")
        if not target.is_file():
            raise ValueError("能力包文件不可用")
        data = target.read_bytes()
        if f"sha256:{hashlib.sha256(data).hexdigest()}" != expected:
            raise ValueError("能力包文件摘要已改变")
        return data

    def skill_paths(self) -> dict[ToolRef, str]:
        """返回精确技能引用对应的正文展示路径。"""
        if self.definition is None:
            return {}
        prefix = f"{self.namespace}/{self.name or self.namespace}/"
        if self.origin != "builtin":
            prefix += f"{self.version}/"
        return {
            ToolRef(self.full_name, self.version, key): prefix + skill.body.path
            for key, skill in self.definition.skills.items()
        }

    def available(self) -> bool:
        """校验安装记录和实际版本目录仍与捕获结果一致。"""
        if self.origin != "installed":
            return self.problem is None
        if self.problem or not self.digest or self.root is None:
            return False
        store = InstalledStore(self.root.parents[2])
        item = store.resolve(self.full_name, self.version)
        try:
            return bool(
                item
                and item.lock
                and item.lock.package_digest == self.digest
                and item.lock.files == self.files
                and collect_files(item.root) == self.files
            )
        except ValueError, OSError:
            return False


def _validate_content(version: PackageVersion) -> None:
    definition = version.definition
    assert definition is not None
    if version.origin == "installed":
        for operation in definition.operations.values():
            if operation.entry:
                version.read(operation.entry.path)
    for skill in definition.skills.values():
        version.read(skill.body.path).decode("utf-8")
        for resource in (
            *skill.assets.values(),
            *skill.references.values(),
            *skill.scripts.values(),
        ):
            data = version.read(resource.path)
            if resource.size is not None and len(data) != resource.size:
                raise ValueError("技能附件大小与声明不符")
            if resource.digest and f"sha256:{hashlib.sha256(data).hexdigest()}" != resource.digest:
                raise ValueError("技能附件摘要与声明不符")


def _capture_installed(item: InstalledVersion) -> PackageVersion:
    row = PackageVersion(
        item.full_name,
        item.namespace,
        None if item.namespace == item.name else item.name,
        item.version,
        "installed",
        item.root,
        item.lock_state,
        item.problem.partition(":")[0] if item.problem else None,
    )
    try:
        path = item.root / DEFINITION_FILE_NAME
        if is_link(path) or not path.is_file():
            raise ValueError("能力声明不可读")
        raw = path.read_text(encoding="utf-8")
        definition = parse_definition(raw, source=item.full_name)
        identity = definition.identity
        if (identity.namespace, identity.name or identity.namespace, identity.version) != (
            item.namespace,
            item.name,
            item.version,
        ):
            return replace(row, problem="identity_mismatch")
        row = replace(row, full_name=identity.full_name, name=identity.name, definition=definition)
    except ValueError, OSError, TypeError, RecursionError, yaml.YAMLError:
        return replace(row, problem=row.problem or "definition_unreadable")
    if item.lock is None:
        return row
    if (item.lock.source.kind == "mcp") != (definition.origin == "mcp") or (
        definition.identity.namespace == "mcp" and definition.origin != "mcp"
    ):
        return replace(row, problem="source_conflict")
    try:
        files = collect_files(item.root)
        if files != item.lock.files or tree_digest(files) != item.lock.package_digest:
            return replace(row, problem="lock_digest_mismatch")
        row = replace(row, files=files, digest=item.lock.package_digest)
        _validate_content(row)
    except ValueError, OSError:
        return replace(row, problem="content_unreadable")
    return row


def _builtin_files(root: Path, definition: AbilityDefinition) -> dict[str, str]:
    """内置版本只标识清单和声明的技能资源，同目录的宿主实现随发行制品交付。"""
    paths = {DEFINITION_FILE_NAME}
    for skill in definition.skills.values():
        paths.add(skill.body.path)
        for group in (skill.assets, skill.references, skill.scripts):
            paths.update(resource.path for resource in group.values())
    # 保留整树的路径和链接检查。缺失的资源由 _validate_content 拒绝。
    return {path: digest for path, digest in collect_files(root).items() if path in paths}


def capture_packages(root: Path | None) -> tuple[bool, tuple[PackageVersion, ...]]:
    """先捕获内建定义，再读取安装版本并隔离来源冲突。"""
    rows: dict[tuple[str, str], PackageVersion] = {}
    for path in sorted(BUILTIN_ROOT.glob(f"*/{DEFINITION_FILE_NAME}")):
        definition = parse_definition(path.read_text(encoding="utf-8"), source=path.parent.name)
        identity = definition.identity
        files = _builtin_files(path.parent, definition)
        row = PackageVersion(
            identity.full_name,
            identity.namespace,
            identity.name,
            identity.version,
            "builtin",
            path.parent,
            "builtin",
            definition=definition,
            files=files,
            digest=tree_digest(files),
        )
        _validate_content(row)
        rows[(row.full_name, row.version)] = row
    installed_available = False
    if root is not None and not is_link(root) and root.is_dir():
        try:
            with os.scandir(root) as entries:
                next(entries, None)
            installed_available = True
        except OSError:
            pass
    if installed_available:
        assert root is not None
        for package in InstalledStore(root).packages():
            for item in package.versions:
                row = _capture_installed(item)
                key = (row.full_name, row.version)
                if key in rows:
                    continue
                if row.namespace == "ghrah":
                    row = replace(row, problem="source_conflict")
                rows[key] = row
    return installed_available, tuple(rows.values())
