# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""把内置定义和安装存储收成观察端目录、详情和包组。

不返回安装根或包目录的绝对路径。定义解析失败时保留该版本，并写入 problem。
包组按身份把定义面和关系库对齐，不另写一张状态表。
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from ghrah.protocol.ability_control import (
    AbilityContentResourceView,
    AbilityExecutionView,
    AbilityInstancesView,
    AbilityInstanceVersionView,
    AbilityInstanceView,
    AbilityMcpMemberView,
    AbilityMcpSnapshotView,
    AbilityNamedResourceView,
    AbilityOperationMemberView,
    AbilityPackageCatalogView,
    AbilityPackageDetailView,
    AbilityPackageGroupAgentView,
    AbilityPackageGroupProjectView,
    AbilityPackageGroupsView,
    AbilityPackageGroupVersionView,
    AbilityPackageGroupView,
    AbilityPackageVersionDetail,
    AbilityPackageVersionProfileView,
    AbilityPackageVersionRow,
    AbilitySkillMemberView,
    AbilityUnboundVersionView,
    AbilityVerifyView,
)
from ghrah.protocol.views.core import AGENT_CONTROL_MEMBER_KEYS

from ghrah.ability.access import AccessError
from ghrah.ability.access.backends import default_grant_roots_within, file_member_paths
from ghrah.ability.loading.ability_catalog import load_ability_definitions
from ghrah.ability.loading.ability_schema import (
    DEFAULT_EXECUTION,
    V1_SEMVER_PATTERN,
    AbilityDefinition,
    definition_from_payload,
)
from ghrah.ability.member import AbilityType, Member
from ghrah.ability.package.installer import AbilityInstaller, InstallerError

_IDENTITY = re.compile(r"^[a-z][a-z0-9_-]*$")


class CatalogError(Exception):
    """目录读取失败。``code`` 映射到管理面错误码。"""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def valid_identity_segment(value: str) -> bool:
    """路径上的 namespace / name 必须符合身份字符集。"""
    return bool(_IDENTITY.fullmatch(value))


def _member_keys(
    definition: AbilityDefinition, *, ability_type: AbilityType = "external"
) -> tuple[list[str], list[str]]:
    """成员键清单（工具/技能分列、升序）；走统一成员记录，不直读定义表。"""
    operations: list[str] = []
    skills: list[str] = []
    for member in definition.to_members(ability_type=ability_type):
        if member.type == "skill":
            skills.append(member.key)
        else:
            operations.append(member.key)
    return operations, skills


def _grantable_operations(definition: AbilityDefinition) -> list[str]:
    """读取可在授权管理面选用的成员，保留可暴露的 MCP 成员。"""
    control = AGENT_CONTROL_MEMBER_KEYS if definition.identity.full_name == "ghrah.core" else ()
    return sorted(
        key
        for key, operation in definition.operations.items()
        if operation.expose and key not in control
    )


def _member_count(definition: AbilityDefinition, *, ability_type: AbilityType = "external") -> int:
    operations, skills = _member_keys(definition, ability_type=ability_type)
    return len(operations) + len(skills)


def _definition_from_payload(payload: dict[str, Any]) -> AbilityDefinition | None:
    """已安装负载里的定义：兼容 v1 / v2 原始 wire 与归一后的字典。"""
    raw = payload.get("definition")
    if not isinstance(raw, dict):
        return None
    try:
        return definition_from_payload(raw, source="installed definition")
    except Exception:
        return None


def _problem(*parts: str | None) -> str | None:
    text = "; ".join(part for part in parts if part)
    return text or None


def _builtin_rows() -> dict[tuple[str, str], AbilityPackageVersionRow]:
    rows: dict[tuple[str, str], AbilityPackageVersionRow] = {}
    for definition in load_ability_definitions().values():
        identity = definition.identity
        key = (identity.full_name, identity.version)
        operations, skills = _member_keys(definition, ability_type="kernel")
        rows[key] = AbilityPackageVersionRow(
            namespace=identity.namespace,
            name=identity.name,
            full_name=identity.full_name,
            title=definition.title,
            origin="builtin",
            version=identity.version,
            member_count=len(operations) + len(skills),
            lock_state="builtin",
            operations=operations,
            grantable_operations=_grantable_operations(definition),
            skills=skills,
        )
    return rows


def _install_root_available(root: Path) -> bool:
    """安装根是否真实可用：不是链接、是目录、且能枚举。

    只判断「能不能读」，不判断里面有没有包：空目录也算可用。
    符号链接与不可读目录按不可用处理，与 ``InstalledStore`` 的枚举口径一致，
    避免 ``installed_available=true`` 却一个已安装包都列不出来。
    """
    if root.is_symlink() or not root.is_dir():
        return False
    try:
        with os.scandir(root) as entries:
            next(entries, None)
    except OSError:
        return False
    return True


def _installed_rows(
    root: str | None,
) -> tuple[bool, dict[tuple[str, str], AbilityPackageVersionRow]]:
    """返回安装侧是否可用，以及按全名和版本索引的行。"""
    if not root:
        return False, {}
    root_path = Path(root)
    if not _install_root_available(root_path):
        return False, {}
    installer = AbilityInstaller(root_path)
    rows: dict[tuple[str, str], AbilityPackageVersionRow] = {}
    grouped: dict[str, list[Any]] = {}
    for record in installer.list():
        grouped.setdefault(record.full_name, []).append(record)
    for full_name, records in grouped.items():
        shown: list[dict[str, Any]]
        try:
            payload = installer.show(full_name)
        except InstallerError as exc:
            payload = None
            show_problem = f"{exc.code}: {exc.message}"
        else:
            show_problem = None
            shown = payload if isinstance(payload, list) else [payload]
        by_version = {}
        if payload is not None:
            for item in shown:
                if isinstance(item, dict) and isinstance(item.get("version"), str):
                    by_version[item["version"]] = item
        for record in records:
            item = by_version.get(record.version, {})
            definition = _definition_from_payload(item) if item else None
            identity_name = definition.identity.name if definition is not None else record.name
            title = definition.title if definition is not None else None
            count = _member_count(definition) if definition is not None else None
            member_operations, member_skills = (
                _member_keys(definition) if definition is not None else ([], [])
            )
            problem = _problem(
                record.problem,
                None if item else show_problem,
                None if definition is not None or not item else "definition_unreadable",
                item.get("problem") if isinstance(item.get("problem"), str) else None,
            )
            rows[(record.full_name, record.version)] = AbilityPackageVersionRow(
                namespace=record.namespace,
                name=identity_name,
                full_name=record.full_name,
                title=title,
                origin="installed",
                version=record.version,
                member_count=count,
                lock_state=record.lock_state,
                problem=problem,
                operations=member_operations,
                grantable_operations=_grantable_operations(definition) if definition else [],
                skills=member_skills,
            )
    return True, rows


def build_package_catalog(install_root: str | None) -> AbilityPackageCatalogView:
    """合并内置树与安装存储。同版本时已安装覆盖内置，并标记 shadowed_builtin。"""
    try:
        builtin = _builtin_rows()
    except Exception as exc:
        raise CatalogError("unavailable", f"内置能力目录不可读：{exc}") from exc
    try:
        available, installed = _installed_rows(install_root)
    except Exception as exc:
        raise CatalogError("unavailable", f"已安装能力目录不可读：{exc}") from exc
    merged = dict(builtin)
    for key, row in installed.items():
        if key in builtin:
            merged[key] = row.model_copy(update={"shadowed_builtin": True})
        else:
            merged[key] = row
    packages = sorted(merged.values(), key=lambda item: (item.full_name, item.version))
    return AbilityPackageCatalogView(installed_available=available, packages=packages)


def _verify_view(installer: AbilityInstaller, full_name: str, version: str) -> AbilityVerifyView:
    result = installer.verify(full_name, version)[0]
    return AbilityVerifyView(
        ok=result.ok,
        code=result.code,
        message=result.message,
        package_digest=result.package_digest,
        actual_digest=result.actual_digest,
        added=list(result.added),
        removed=list(result.removed),
        changed=list(result.changed),
    )


def _version_sort_key(version: str) -> tuple[int, ...]:
    """版本排序键：按段做数值比较（``1.10.0`` 排在 ``1.9.0`` 之后）。

    版本目录名是唯一可用的事实来源，所以这里必须数值化，不能按字符串排序。
    段数不足补 0；非数字段（非法版本）退化到 0，保证排序不抛异常。
    """
    parts: list[int] = []
    for item in version.split("."):
        try:
            parts.append(int(item))
        except ValueError:
            parts.append(0)
    while len(parts) < 3:
        parts.append(0)
    return tuple(parts)


def _detail_from_definition(
    definition: AbilityDefinition,
    *,
    origin: str,
    lock_state: str,
    problem: str | None,
    verify: AbilityVerifyView | None,
    shadowed: bool,
    latest: bool = False,
) -> AbilityPackageVersionDetail:
    """版本详情：成员清单同样走统一成员记录。"""
    ability_type: AbilityType = "kernel" if origin == "builtin" else "external"
    operations, skills = _member_keys(definition, ability_type=ability_type)
    return AbilityPackageVersionDetail(
        version=definition.identity.version,
        origin=origin,  # type: ignore[arg-type]
        title=definition.title,
        description=definition.description,
        operations=operations,
        skills=skills,
        lock_state=lock_state,
        problem=problem,
        verify=verify,
        shadowed_builtin=shadowed,
        is_latest=latest,
    )


def build_package_detail(
    install_root: str | None, namespace: str, name: str
) -> AbilityPackageDetailView:
    """读取一个两段身份的包。两边都没有时抛 not_found。"""
    if not valid_identity_segment(namespace) or not valid_identity_segment(name):
        raise CatalogError("invalid_request", "能力包身份不合法")
    full_name = f"{namespace}.{name}"
    versions: list[AbilityPackageVersionDetail] = []
    builtin_versions: dict[str, AbilityDefinition] = {}
    try:
        for definition in load_ability_definitions().values():
            identity = definition.identity
            if identity.namespace == namespace and identity.name == name:
                builtin_versions[identity.version] = definition
    except Exception as exc:
        raise CatalogError("unavailable", f"内置能力目录不可读：{exc}") from exc

    installed_versions: dict[str, tuple[AbilityDefinition | None, str | None, str]] = {}
    installer: AbilityInstaller | None = None
    if install_root:
        installer = AbilityInstaller(Path(install_root))
        try:
            payload = installer.show(full_name)
        except InstallerError as exc:
            if exc.code != "not_installed":
                raise CatalogError("unavailable", exc.message) from exc
            payload = None
        if payload is not None:
            shown = payload if isinstance(payload, list) else [payload]
            for item in shown:
                if not isinstance(item, dict) or not isinstance(item.get("version"), str):
                    continue
                definition = _definition_from_payload(item)
                problem = _problem(
                    item.get("problem") if isinstance(item.get("problem"), str) else None,
                    None if definition is not None else "definition_unreadable",
                )
                lock_state = item.get("lock_state")
                installed_versions[item["version"]] = (
                    definition,
                    problem,
                    lock_state if isinstance(lock_state, str) else "missing",
                )

    version_names = sorted(set(builtin_versions) | set(installed_versions), key=_version_sort_key)
    if not version_names:
        raise CatalogError("not_found", f"未找到能力包：{full_name}")
    # 内核件随源码发布、没有版本概念：只有已安装的能力件才参与「最新版本」。
    latest_version = next(
        (name for name in reversed(version_names) if name in installed_versions), None
    )
    for version in version_names:
        latest = latest_version is not None and version == latest_version
        installed = installed_versions.get(version)
        builtin = builtin_versions.get(version)
        if installed is not None:
            definition, problem, lock_state = installed
            verify = None
            if installer is not None and definition is not None:
                try:
                    verify = _verify_view(installer, full_name, version)
                except InstallerError as exc:
                    verify = AbilityVerifyView(ok=False, code=exc.code, message=exc.message)
            if definition is None:
                versions.append(
                    AbilityPackageVersionDetail(
                        version=version,
                        origin="installed",
                        lock_state=lock_state,
                        problem=problem,
                        shadowed_builtin=builtin is not None,
                        is_latest=latest,
                    )
                )
                continue
            versions.append(
                _detail_from_definition(
                    definition,
                    origin="installed",
                    lock_state=lock_state,
                    problem=problem,
                    verify=verify,
                    shadowed=builtin is not None,
                    latest=latest,
                )
            )
            continue
        assert builtin is not None
        versions.append(
            _detail_from_definition(
                builtin,
                origin="builtin",
                lock_state="builtin",
                problem=None,
                verify=None,
                shadowed=False,
                latest=latest,
            )
        )
    return AbilityPackageDetailView(
        namespace=namespace,
        name=name,
        full_name=full_name,
        versions=versions,
        latest_version=latest_version,
    )


def _identity_of(definition: dict[str, Any]) -> tuple[str | None, str | None, str | None]:
    identity = definition.get("identity")
    if not isinstance(identity, dict):
        return None, None, None
    namespace = identity.get("namespace")
    name = identity.get("name")
    if not isinstance(namespace, str):
        return None, None, None
    full_name = namespace if not isinstance(name, str) or not name else f"{namespace}.{name}"
    title = definition.get("title")
    return full_name, title if isinstance(title, str) else None, None


def _dict_member_count(definition: dict[str, Any]) -> int | None:
    """已提交定义的成员数：原始 wire（v1/v2）与归一字典都能算出。"""
    try:
        parsed = definition_from_payload(definition, source="instance definition")
    except Exception:
        return None
    return _member_count(parsed)


async def build_instances_view(store: Any, operator: Any) -> AbilityInstancesView:
    """列出本作用域已提交的实例和版本，不改当前选择，不返回实例根。"""
    try:
        instance_ids = await store.list_instances(operator)
        stored_versions = await store.list_versions(operator)
    except AccessError as exc:
        raise CatalogError(getattr(exc, "code", None) or "unavailable", "能力关系库拒绝") from exc

    parsed: list[tuple[Any, str | None, str | None, int | None, str | None]] = []
    for version in stored_versions:
        try:
            definition = version.definition()
            parsed.append(
                (
                    version,
                    definition.identity.full_name,
                    definition.title,
                    _member_count(definition),
                    None,
                )
            )
        except Exception as exc:
            parsed.append((version, None, None, None, f"definition_unreadable: {exc}"))

    instances: list[AbilityInstanceView] = []
    claimed: set[str] = set()
    for instance_id in instance_ids:
        try:
            row = await store.instance(instance_id)
        except AccessError as exc:
            instances.append(
                AbilityInstanceView(
                    instance_id=instance_id,
                    revision=0,
                    selected_digest="",
                    problem=getattr(exc, "code", None) or "not_found",
                )
            )
            continue
        definition = row.get("definition") if isinstance(row.get("definition"), dict) else {}
        full_name, title, _ = _identity_of(definition)
        selected = str(row.get("digest") or "")
        revision = int(row.get("revision") or 0)
        matched: list[AbilityInstanceVersionView] = []
        for version, version_name, _title, count, problem in parsed:
            if full_name is None or version_name != full_name:
                continue
            claimed.add(version.digest)
            digest = version.definition_digest if problem is None else None
            matched.append(
                AbilityInstanceVersionView(
                    digest=version.digest,
                    definition_digest=digest,
                    member_count=count,
                    selected=version.digest == selected,
                    problem=problem,
                )
            )
        instances.append(
            AbilityInstanceView(
                instance_id=instance_id,
                revision=revision,
                selected_digest=selected,
                full_name=full_name,
                title=title,
                member_count=_dict_member_count(definition),
                versions=matched,
            )
        )

    unbound = [
        AbilityUnboundVersionView(
            digest=version.digest,
            full_name=version_name,
            definition_digest=version.definition_digest if problem is None else None,
            member_count=count,
            problem=problem,
        )
        for version, version_name, _title, count, problem in parsed
        if version.digest not in claimed
    ]
    return AbilityInstancesView(
        project_id=operator.scope_id, instances=instances, unbound_versions=unbound
    )


@dataclass
class _GroupDraft:
    """对齐过程中的一行。只在本模块内使用，不进入响应。"""

    namespace: str | None = None
    name: str | None = None
    full_name: str | None = None
    title: str | None = None
    version: str | None = None
    origin: Literal["builtin", "installed"] | None = None
    lock_state: str | None = None
    problem: str | None = None
    shadowed_builtin: bool = False
    member_count: int | None = None
    operations: tuple[str, ...] = ()
    grantable_operations: tuple[str, ...] = ()
    path_operations: tuple[str, ...] = ()
    default_allowed_roots: list[str] | None = None
    skills: tuple[str, ...] = ()
    digest: str | None = None
    instance_id: str | None = None
    instance_revision: int | None = None
    selected: bool = False


@dataclass
class _StoredVersion:
    """关系库里读到的一个版本，定义解析失败时只留下摘要和问题。"""

    digest: str
    full_name: str | None
    namespace: str | None
    name: str | None
    title: str | None
    version: str | None
    member_count: int | None
    problem: str | None
    grantable_operations: tuple[str, ...] = ()
    path_operations: tuple[str, ...] = ()
    skills: tuple[str, ...] = ()


@dataclass
class _InstanceFact:
    """一个实例的身份、修订和当前选中摘要。"""

    instance_id: str
    revision: int
    selected_digest: str
    full_name: str | None
    title: str | None
    instance_root: str | None


def _draft_from_catalog(row: AbilityPackageVersionRow) -> _GroupDraft:
    return _GroupDraft(
        namespace=row.namespace,
        name=row.name,
        full_name=row.full_name,
        title=row.title,
        version=row.version,
        origin=row.origin,
        lock_state=row.lock_state,
        problem=row.problem,
        shadowed_builtin=row.shadowed_builtin,
        member_count=row.member_count,
        operations=tuple(row.operations),
        grantable_operations=tuple(row.grantable_operations),
        skills=tuple(row.skills),
    )


def _parse_stored_version(version: Any) -> _StoredVersion:
    try:
        definition = version.definition()
    except Exception as exc:
        return _StoredVersion(
            digest=version.digest,
            full_name=None,
            namespace=None,
            name=None,
            title=None,
            version=None,
            member_count=None,
            problem=f"definition_unreadable: {exc}",
        )
    grantable = _grantable_operations(definition)
    payload = definition.model_dump(mode="json")
    return _StoredVersion(
        digest=version.digest,
        full_name=definition.identity.full_name,
        namespace=definition.identity.namespace,
        name=definition.identity.name,
        title=definition.title,
        version=definition.identity.version,
        member_count=_member_count(definition),
        problem=None,
        grantable_operations=tuple(grantable),
        path_operations=tuple(key for key in grantable if file_member_paths(payload, key)),
        skills=tuple(sorted(definition.skills)),
    )


def _missing_draft(stored: _StoredVersion) -> _GroupDraft:
    """定义面没有这一行时，仍保留已提交版本，并标出问题。"""
    return _GroupDraft(
        namespace=stored.namespace,
        name=stored.name,
        full_name=stored.full_name,
        title=stored.title,
        version=stored.version,
        problem=stored.problem or "definition_missing",
        member_count=stored.member_count,
        grantable_operations=stored.grantable_operations,
        path_operations=stored.path_operations,
        skills=stored.skills,
        digest=stored.digest,
    )


def _group_key(draft: _GroupDraft) -> str:
    if draft.full_name:
        return draft.full_name
    return f"digest:{draft.digest or ''}"


def _catalog_error(exc: AccessError) -> CatalogError:
    code = getattr(exc, "code", None) or "unavailable"
    return CatalogError(code, "能力关系库拒绝")


async def _load_relation(
    store: Any, operator: Any, agent_id: str | None
) -> tuple[list[_StoredVersion], list[_InstanceFact], dict[str, str]]:
    """读取版本、实例，以及这个 Agent 的授予。没有 Agent 行时授予为空。"""
    try:
        stored_versions = await store.list_versions(operator)
        instance_ids = await store.list_instances(operator)
    except AccessError as exc:
        raise _catalog_error(exc) from exc

    stored = [_parse_stored_version(version) for version in stored_versions]
    instances: list[_InstanceFact] = []
    for instance_id in instance_ids:
        try:
            row = await store.instance(instance_id)
        except AccessError as exc:
            if getattr(exc, "code", None) == "not_found":
                continue
            raise _catalog_error(exc) from exc
        full_name = None
        title = None
        try:
            definition = definition_from_payload(row["definition"], source="instance definition")
            full_name = definition.identity.full_name
            title = definition.title
        except Exception:
            full_name = None
        instances.append(
            _InstanceFact(
                instance_id=str(row.get("id") or instance_id),
                revision=int(row.get("revision") or 0),
                selected_digest=str(row.get("digest") or ""),
                full_name=full_name,
                title=title,
                instance_root=row.get("root"),
            )
        )

    aliases: dict[str, str] = {}
    if agent_id is None:
        return stored, instances, aliases
    try:
        grants = await store.grants(operator, agent_id)
    except AccessError as exc:
        if getattr(exc, "code", None) == "not_found":
            return stored, instances, aliases
        raise _catalog_error(exc) from exc
    for grant in sorted(grants, key=lambda item: item.alias):
        aliases.setdefault(grant.instance_id, grant.alias)
    return stored, instances, aliases


def _assign_stored(
    groups: dict[str, list[_GroupDraft]],
    stored: list[_StoredVersion],
    selected_digests: set[str],
) -> None:
    """把已提交版本填进同身份同版本的定义行；对不上的另起一行。"""
    open_rows: dict[tuple[str, str], list[_GroupDraft]] = {}
    for drafts in groups.values():
        for draft in drafts:
            if draft.full_name and draft.version and draft.origin is not None:
                open_rows.setdefault((draft.full_name, draft.version), []).append(draft)

    def _order(item: _StoredVersion) -> tuple[int, str]:
        preferred = 0 if item.digest in selected_digests else 1
        return (preferred, item.digest)

    for item in sorted(stored, key=_order):
        if item.full_name and item.version and item.problem is None:
            matches = open_rows.get((item.full_name, item.version), [])
            if matches:
                draft = matches.pop(0)
                draft.digest = item.digest
                draft.grantable_operations = item.grantable_operations
                draft.path_operations = item.path_operations
                draft.skills = item.skills
                continue
        draft = _missing_draft(item)
        groups.setdefault(_group_key(draft), []).append(draft)


def _attach_instances(
    groups: dict[str, list[_GroupDraft]],
    instances: list[_InstanceFact],
    aliases: dict[str, str],
    deployment_roots: tuple[str, ...] | None,
) -> None:
    """按版本摘要关联实例；多实例时优先展示当前 Agent 实际获授的实例。"""
    counts: dict[str | None, int] = {}
    for fact in instances:
        counts[fact.full_name] = counts.get(fact.full_name, 0) + 1
    for fact in instances:
        matched = groups.get(fact.full_name, []) if fact.full_name else []
        if not matched:
            matched = [
                draft
                for drafts in groups.values()
                for draft in drafts
                if draft.digest and draft.digest == fact.selected_digest
            ]
        if not matched:
            draft = _GroupDraft(
                full_name=fact.full_name,
                title=fact.title,
                digest=fact.selected_digest or None,
                problem="definition_missing" if fact.full_name else "definition_unreadable",
                instance_id=fact.instance_id,
                instance_revision=fact.revision,
                selected=bool(fact.selected_digest),
            )
            groups.setdefault(_group_key(draft), []).append(draft)
            continue
        for draft in matched:
            selected = bool(draft.digest) and draft.digest == fact.selected_digest
            if not selected and (draft.instance_id is not None or counts[fact.full_name] > 1):
                continue
            if selected and draft.selected and fact.instance_id not in aliases:
                continue
            draft.instance_id = fact.instance_id
            draft.instance_revision = fact.revision
            draft.selected = selected
            if selected and draft.path_operations and deployment_roots is not None:
                try:
                    draft.default_allowed_roots = default_grant_roots_within(
                        fact.instance_root, deployment_roots
                    )
                except OSError, RuntimeError, ValueError:
                    # 与写入侧一致，无法解析部署路径时没有可用默认根。
                    draft.default_allowed_roots = []


def _version_view(
    draft: _GroupDraft, scope: str, aliases: dict[str, str], *, latest: bool = False
) -> AbilityPackageGroupVersionView:
    project = None
    agent = None
    if scope != "distribution":
        project = AbilityPackageGroupProjectView(
            committed=draft.digest is not None,
            digest=draft.digest,
            instance_id=draft.instance_id,
            selected=draft.selected,
            instance_revision=draft.instance_revision,
        )
    if scope == "agent":
        alias = aliases.get(draft.instance_id or "")
        granted = bool(draft.selected and draft.instance_id and alias)
        agent = AbilityPackageGroupAgentView(granted=granted, alias=alias if granted else None)
    ability_type = "external" if draft.origin == "installed" else "kernel"
    return AbilityPackageGroupVersionView(
        version=draft.version,
        origin=draft.origin,
        ability_type=ability_type,
        lock_state=draft.lock_state,
        problem=draft.problem,
        shadowed_builtin=draft.shadowed_builtin,
        is_latest=latest,
        operations=list(draft.operations),
        grantable_operations=list(draft.grantable_operations),
        path_operations=list(draft.path_operations),
        default_allowed_roots=(
            draft.default_allowed_roots if agent is not None and not agent.granted else None
        ),
        skills=list(draft.skills),
        member_count=draft.member_count,
        project=project,
        agent=agent,
    )


def _group_view(
    drafts: list[_GroupDraft], scope: str, aliases: dict[str, str]
) -> AbilityPackageGroupView:
    named = next((draft for draft in drafts if draft.namespace), drafts[0])
    title = next((draft.title for draft in drafts if draft.title), None)
    # 版本目录名是唯一事实来源：按数值排序，「最新」取最大的**已安装**版本
    # （内核件随源码发布，没有版本概念，不参与判定）。
    versions = sorted(
        drafts, key=lambda draft: (_version_sort_key(draft.version or ""), draft.digest or "")
    )
    latest = next(
        (
            draft.version
            for draft in reversed(versions)
            if draft.version and draft.origin == "installed"
        ),
        None,
    )
    # 可选版本：能力件取最新版本，内核件取其唯一版本（本来就没有版本选择）。
    selectable = (
        next((draft for draft in reversed(versions) if draft.version == latest), None)
        or versions[-1]
    )
    rows = []
    for draft in versions:
        rows.append(
            _version_view(
                draft,
                scope,
                aliases,
                latest=bool(draft.version) and draft.version == latest,
            )
        )
    kernel = all(draft.origin != "installed" for draft in drafts)
    return AbilityPackageGroupView(
        namespace=named.namespace,
        name=named.name,
        full_name=named.full_name,
        title=title,
        ability_type="kernel" if kernel else "external",
        versions=rows,
        latest_version=latest,
        operations=list(selectable.operations),
        skills=list(selectable.skills),
    )


async def build_package_groups(
    install_root: str | None,
    *,
    store: Any | None = None,
    operator: Any | None = None,
    project_id: str | None = None,
    agent_id: str | None = None,
    deployment_roots: tuple[str, ...] | None = None,
) -> AbilityPackageGroupsView:
    """按包身份对齐定义面和关系库，不写库，也不返回安装根或实例根。

    没有项目时只返回发行版。给出项目时补上是否已提交、实例标识和当前选中摘要。
    Agent 范围还包含授予状态和未授予路径成员的默认根预览。
    """
    if agent_id is not None and project_id is None:
        raise CatalogError("invalid_request", "读取 Agent 包组需要项目")
    if project_id is not None and (store is None or operator is None):
        raise CatalogError("invalid_request", "读取项目包组需要关系库")

    if agent_id is not None:
        scope = "agent"
    elif project_id is not None:
        scope = "project"
    else:
        scope = "distribution"

    catalog = build_package_catalog(install_root)
    groups: dict[str, list[_GroupDraft]] = {}
    for row in catalog.packages:
        draft = _draft_from_catalog(row)
        groups.setdefault(_group_key(draft), []).append(draft)

    aliases: dict[str, str] = {}
    if project_id is not None:
        stored, instances, aliases = await _load_relation(store, operator, agent_id)
        selected = {fact.selected_digest for fact in instances if fact.selected_digest}
        _assign_stored(groups, stored, selected)
        _attach_instances(
            groups, instances, aliases, (deployment_roots or ()) if scope == "agent" else None
        )

    ordered = sorted(groups, key=lambda key: (key.startswith("digest:"), key))
    return AbilityPackageGroupsView(
        scope=scope,
        installed_available=catalog.installed_available,
        project_id=project_id,
        agent_id=agent_id,
        groups=[_group_view(groups[key], scope, aliases) for key in ordered],
    )


# --------------------------------------------------------------- 版本画像


class _ContentPathError(ValueError):
    """定义面声明的内容路径不是包内相对路径，不能进响应。"""


def _relative_content_path(path: str) -> str:
    """把声明路径收窄为包内相对路径。

    画像只输出相对路径：绝对路径、盘符、``..`` 与空段一律判为非法，
    避免把安装根或包目录带进响应。
    """
    candidate = path.replace("\\", "/")
    if not candidate or candidate.startswith("/") or re.match(r"^[A-Za-z]:", candidate):
        raise _ContentPathError(path)
    if any(part in ("", ".", "..") for part in candidate.split("/")):
        raise _ContentPathError(path)
    return candidate


def _content_view(
    path: str, media_type: str, size: int | None = None, digest: str | None = None
) -> AbilityContentResourceView:
    """内容资源视图；``path`` 必须是包内相对路径。"""
    return AbilityContentResourceView(
        path=_relative_content_path(path), media_type=media_type, size=size, digest=digest
    )


def _named_resource_views(resources: Mapping[str, Any]) -> list[AbilityNamedResourceView]:
    """技能附件视图，按附件键升序（输入是成员记录里的 ``data.<role>``）。"""
    return [
        AbilityNamedResourceView(
            key=key,
            path=_relative_content_path(str(resource["path"])),
            media_type=str(resource["media_type"]),
            size=resource.get("size"),
            digest=resource.get("digest"),
        )
        for key, resource in sorted(resources.items())
    ]


def _execution_view(execution: Mapping[str, Any]) -> AbilityExecutionView:
    """执行约束视图；只读镜像定义面的 ``data.execution``。"""
    return AbilityExecutionView(
        mode=execution["mode"],
        timeout_ms=int(execution["timeout_ms"]),
        cancellation=execution["cancellation"],
        on_revoke=execution["on_revoke"],
        retry=execution["retry"],
    )


def _operation_member_view(member: Member) -> AbilityOperationMemberView:
    """一个可执行成员的只读裁切；``entry`` 是包内相对路径。"""
    data = member.data
    mcp = None
    if member.type == "mcp":
        mcp = AbilityMcpMemberView(server=str(data["server"]), tool=str(data["tool"]))
    entry = None
    if "path" in data:
        entry = _content_view(member.package_relative_path(), "text/x-python")
    return AbilityOperationMemberView(
        key=member.key,
        title=str(data["title"]),
        description=str(data["description"]),
        input_schema=dict(data["input_schema"]),
        output_schema=dict(data["output_schema"]),
        effects=list(data.get("effects") or []),
        tags=list(data.get("tags") or []),
        resources=dict(data.get("resources") or {}),
        permissions=dict(data.get("permissions") or {}),
        expose=bool(data.get("expose", True)),
        execution=_execution_view(data.get("execution") or DEFAULT_EXECUTION),
        mcp=mcp,
        entry=entry,
    )


def _skill_member_view(member: Member) -> AbilitySkillMemberView:
    """一个技能成员的只读裁切；正文与附件都是包内相对路径。"""
    data = member.data
    return AbilitySkillMemberView(
        key=member.key,
        title=str(data["title"]),
        description=str(data["description"]),
        tags=list(data.get("tags") or []),
        body=_content_view(member.package_relative_path(), str(data["media_type"])),
        assets=_named_resource_views(data.get("assets") or {}),
        references=_named_resource_views(data.get("references") or {}),
        scripts=_named_resource_views(data.get("scripts") or {}),
    )


def _member_views(
    definition: AbilityDefinition, *, ability_type: AbilityType = "external"
) -> tuple[list[AbilityOperationMemberView], list[AbilitySkillMemberView]]:
    """成员视图：先统一转成成员记录再投影，工具与技能都按键升序。"""
    operations: list[AbilityOperationMemberView] = []
    skills: list[AbilitySkillMemberView] = []
    for member in definition.to_members(ability_type=ability_type):
        if member.type == "skill":
            skills.append(_skill_member_view(member))
        else:
            operations.append(_operation_member_view(member))
    return operations, skills


def _strip_install_paths(text: str | None, *, install_root: str | None) -> str | None:
    """裁掉安装域文本里的安装根前缀；响应里不得出现包目录绝对路径。"""
    if not text:
        return None
    if install_root:
        base = str(Path(install_root))
        text = text.replace(base + os.sep, "").replace(base, "[package]")
    return text or None


def _safe_verify_view(
    installer: AbilityInstaller, full_name: str, version: str, *, install_root: str | None
) -> AbilityVerifyView:
    """复用既有校验；失败按 ``InstallerError`` 转失败视图，不把整页变 500。"""
    try:
        view = _verify_view(installer, full_name, version)
    except InstallerError as exc:
        return AbilityVerifyView(
            ok=False,
            code=exc.code,
            message=_strip_install_paths(exc.message, install_root=install_root),
        )
    return view.model_copy(
        update={"message": _strip_install_paths(view.message, install_root=install_root)}
    )


def _mcp_snapshot_view(definition: AbilityDefinition, raw: Any) -> AbilityMcpSnapshotView | None:
    """已安装 MCP 包的安装快照健康；来源包不得伪造。"""
    if definition.origin != "mcp" or not isinstance(raw, dict) or not raw:
        return None
    server = (definition.mcp or {}).get("server")
    fetched_at = raw.get("fetched_at")
    if not isinstance(server, str) or not server:
        return None
    if not isinstance(fetched_at, str) or not fetched_at:
        return None
    stale = raw.get("stale")
    last_error = raw.get("last_error")
    return AbilityMcpSnapshotView(
        server=server,
        fetched_at=fetched_at,
        stale=stale if isinstance(stale, bool) else False,
        last_error=last_error if isinstance(last_error, str) else None,
    )


def _builtin_profile(
    definition: AbilityDefinition, *, namespace: str, name: str
) -> AbilityPackageVersionProfileView:
    """内置版本的画像：不校验、不探测，不返回 MCP 快照。"""
    try:
        operations, skills = _member_views(definition, ability_type="kernel")
    except (TypeError, ValueError) as exc:
        raise CatalogError("unavailable", f"内置能力定义不可投影：{exc}") from exc
    return AbilityPackageVersionProfileView(
        namespace=namespace,
        name=name,
        full_name=f"{namespace}.{name}",
        version=definition.identity.version,
        origin="builtin",
        definition_origin=definition.origin,
        title=definition.title,
        description=definition.description,
        lock_state="builtin",
        problem=None,
        shadowed_builtin=False,
        verify=None,
        mcp=None,
        operations=operations,
        skills=skills,
    )


def _installed_profile(
    installer: AbilityInstaller,
    payload: dict[str, Any],
    *,
    namespace: str,
    name: str,
    version: str,
    builtin: AbilityDefinition | None,
    install_root: str | None,
) -> AbilityPackageVersionProfileView:
    """已安装版本的画像；定义不可读时降级为 200 的可解释问题。"""
    full_name = f"{namespace}.{name}"
    definition = _definition_from_payload(payload)
    raw_problem = payload.get("problem")
    problem = _strip_install_paths(
        raw_problem if isinstance(raw_problem, str) else None, install_root=install_root
    )
    raw_lock_state = payload.get("lock_state")
    lock_state = raw_lock_state if isinstance(raw_lock_state, str) and raw_lock_state else "missing"
    title: str | None = None
    description: str | None = None
    definition_origin: Literal["source", "mcp"] | None = None
    verify: AbilityVerifyView | None = None
    mcp: AbilityMcpSnapshotView | None = None
    operations: list[AbilityOperationMemberView] = []
    skills: list[AbilitySkillMemberView] = []
    if definition is None:
        problem = _problem(problem, "definition_unreadable")
    else:
        try:
            operations, skills = _member_views(definition)
        except TypeError, ValueError:
            problem = _problem(problem, "definition_unreadable")
        else:
            definition_origin = definition.origin
            title = definition.title
            description = definition.description
            verify = _safe_verify_view(installer, full_name, version, install_root=install_root)
            mcp = _mcp_snapshot_view(definition, payload.get("mcp"))
    return AbilityPackageVersionProfileView(
        namespace=namespace,
        name=name,
        full_name=full_name,
        version=version,
        origin="installed",
        definition_origin=definition_origin,
        title=title,
        description=description,
        lock_state=lock_state,
        problem=problem,
        shadowed_builtin=builtin is not None,
        verify=verify,
        mcp=mcp,
        operations=operations,
        skills=skills,
    )


def validate_package_version(namespace: str, name: str, version: str) -> str:
    """校验身份和版本，返回安装存储使用的完整包名。"""
    if not valid_identity_segment(namespace) or not valid_identity_segment(name):
        raise CatalogError("invalid_request", "能力包身份不合法")
    if not V1_SEMVER_PATTERN.fullmatch(version):
        raise CatalogError("invalid_request", "能力包版本必须是 SemVer core 三段")
    return f"{namespace}.{name}"


def read_installed_version(
    install_root: str | None, full_name: str, version: str
) -> dict[str, Any]:
    """按已校验的身份读取安装记录，错误信息不包含本机路径。"""
    missing = f"未找到已安装能力包：{full_name}@{version}"
    if not install_root:
        raise CatalogError("not_found", missing)
    try:
        payload = AbilityInstaller(Path(install_root)).show(full_name, version)
    except InstallerError as exc:
        if exc.code == "not_installed":
            raise CatalogError("not_found", missing) from exc
        raise CatalogError("unavailable", f"读取已安装能力包失败（{exc.code}）") from exc
    except OSError as exc:
        raise CatalogError("unavailable", "已安装能力包目录不可读") from exc
    if not isinstance(payload, dict):
        raise CatalogError("unavailable", "已安装能力包数据不完整")
    return payload


def build_version_profile(
    install_root: str | None, namespace: str, name: str, version: str
) -> AbilityPackageVersionProfileView:
    """读取一个能力包版本的只读画像。

    已安装版本优先于同版本内置（并标记 ``shadowed_builtin``）；已安装定义
    不可读时降级为 200 画像（``problem`` 非空、成员为空），不把整页变 500。
    安装根不存在或不可读时，内置版本仍可读；只有版本完全不存在才 ``not_found``。

    Args:
        install_root: 发行版级安装存储根；``None`` 表示只读内置树。
        namespace: 包身份第一段（须符合身份字符集）。
        name: 包身份第二段（须符合身份字符集）。
        version: 版本（须是 SemVer core 三段）。

    Returns:
        版本画像；``path`` 一律包内相对路径。

    Raises:
        CatalogError: ``invalid_request`` / ``not_found`` / ``unavailable``。
    """
    full_name = validate_package_version(namespace, name, version)

    try:
        definitions = load_ability_definitions()
    except Exception as exc:
        raise CatalogError("unavailable", f"内置能力目录不可读：{exc}") from exc
    builtin = next(
        (
            definition
            for definition in definitions.values()
            if definition.identity.full_name == full_name and definition.identity.version == version
        ),
        None,
    )

    payload: dict[str, Any] | None = None
    installer: AbilityInstaller | None = None
    if install_root:
        root = Path(install_root)
        if _install_root_available(root):
            installer = AbilityInstaller(root)
            try:
                payload = read_installed_version(install_root, full_name, version)
            except CatalogError as exc:
                if exc.code != "not_found" and builtin is None:
                    raise
        elif builtin is None:
            if root.exists() or root.is_symlink():
                raise CatalogError("unavailable", "已安装能力目录不可读")
            raise CatalogError("not_found", f"未找到能力包版本：{full_name}@{version}")

    if payload is not None and installer is not None:
        return _installed_profile(
            installer,
            payload,
            namespace=namespace,
            name=name,
            version=version,
            builtin=builtin,
            install_root=install_root,
        )
    if builtin is not None:
        return _builtin_profile(builtin, namespace=namespace, name=name)
    raise CatalogError("not_found", f"未找到能力包版本：{full_name}@{version}")
