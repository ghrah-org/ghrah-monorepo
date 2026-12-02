# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""从受信调用提取路径与命令意图；未知成员一律不可判定。"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from pathlib import Path
from typing import Any

from ghrah.ability.permissions.authority.model import (
    CallIntent,
    PermissionFacts,
    arguments_digest,
    deployment_roots,
    intersect_roots,
)
from ghrah.ability.permissions.command_scope import normalize_command_entry
from ghrah.ability.permissions.scope import EffectivePermission
from ghrah.ability.provider_contracts import (
    CLUSTER_CONTRACT,
    CORE_CONTRACT,
    FS_CONTRACT,
    MCP_CONTRACT,
    PYTHON_CONTRACT,
    SHELL_CONTRACT,
)
from ghrah.manifest.types import PermissionFlags

__all__ = [
    "FS_WRITE_MEMBERS",
    "classify_member",
    "extract_intent",
    "permission_facts",
]


FS_WRITE_MEMBERS = frozenset({"write_file", "edit_file", "delete_file", "move_file"})
"""文件成员中会修改磁盘的成员键。"""

_CAPABILITIES = ("fs_write", "shell_access", "net_access")


def with_working_roots(
    scope: EffectivePermission, grant: tuple[str, ...], ceiling: tuple[str, ...]
) -> EffectivePermission:
    """目录只决定基座。隐式声明范围沿用已批准文件根。"""
    roots = intersect_roots(grant, ceiling)
    return replace(
        scope,
        sandbox_roots=roots,
        allowed_paths=roots if scope.allowed_paths is None else scope.allowed_paths,
    )


def permission_facts(
    definition: Mapping[str, Any],
    member: str,
    declared: PermissionFlags,
    scope: EffectivePermission,
    *,
    grant: tuple[str, ...],
    workspace_root: str | None,
    filesystem_roots: tuple[str, ...],
    auto_approved: bool,
    require_approval_by_default: bool,
    safe_extra_commands: tuple[str, ...],
    safe_extra_sub_commands: tuple[tuple[str, tuple[str, ...]], ...],
) -> PermissionFacts:
    """按同一口径为运行审查与配置试算派生成员事实。"""
    ceiling = deployment_roots(workspace_root, filesystem_roots)
    required, mutation = classify_member(definition, member, declared)
    return PermissionFacts(
        ceiling=ceiling,
        grant=grant,
        effective=intersect_roots(grant, ceiling),
        scope=scope,
        workspace_root=workspace_root,
        required=required,
        mutation=mutation,
        auto_approved=auto_approved,
        require_approval_by_default=require_approval_by_default,
        safe_extra_commands=safe_extra_commands,
        safe_extra_sub_commands=safe_extra_sub_commands,
    )


def _required_string(schema: Mapping[str, Any], name: str) -> bool:
    """输入 schema 是否把该参数列为必填。"""
    required = schema.get("required", ())
    return isinstance(required, list | tuple) and name in required


def _resolve_path(value: str, workspace_root: str | None) -> Path | None:
    """把参数路径归一成绝对路径；相对路径缺基准时不可判定。"""
    path = Path(value)
    if path.is_absolute():
        return path.resolve()
    if workspace_root is None:
        return None
    return (Path(workspace_root) / path).resolve()


def _member_operation(definition: Mapping[str, Any], member: str) -> Mapping[str, Any] | None:
    """读取成员定义；未知成员返回 ``None``。"""
    operations = definition.get("operations", {})
    operation = operations.get(member) if isinstance(operations, Mapping) else None
    return operation if isinstance(operation, Mapping) else None


def extract_intent(
    definition: Mapping[str, Any],
    member: str,
    arguments: Mapping[str, Any],
    *,
    workspace_root: str | None,
    mutation: bool = False,
    member_type: str = "operation",
) -> CallIntent:
    """按成员契约提取路径、命令与修改意图。

    Args:
        definition: 已提交的能力定义面。
        member: 成员键。
        arguments: 本次调用参数（应已由运行时准备）。
        workspace_root: 相对路径的解释基准。
        mutation: 该成员是否修改类；无法判断时由调用方传 ``True``。
        member_type: 成员类型（``operation`` / ``mcp``）。

    Returns:
        调用意图；无法可靠解释时 ``undecidable`` 为真，审查器据此拒绝。
    """
    digest = arguments_digest(dict(arguments))
    # 延迟到调用期导入：access 包的 __init__ 会反向引用启动物化层。
    from ghrah.ability.access.backends import admission_for

    admission = admission_for(definition, member)
    if admission is None:
        return CallIntent(
            member=member,
            member_type=member_type,
            mutation=True,
            undecidable=True,
            reason=f"member '{member}' has no registered backend admission",
            arguments_digest=digest,
        )
    operation = _member_operation(definition, member) or {}
    schema = operation.get("input_schema", {})
    if not isinstance(schema, Mapping):
        schema = {}

    paths: list[str] = []
    properties = schema.get("properties", {})
    for name in admission.path_arguments:
        raw = arguments.get(name)
        if raw is None:
            if _required_string(schema, name):
                return CallIntent(
                    member=member,
                    member_type=member_type,
                    mutation=mutation,
                    undecidable=True,
                    reason=f"path argument '{name}' is missing",
                    arguments_digest=digest,
                )
            if name in arguments:
                continue
            property_schema = properties.get(name) if isinstance(properties, Mapping) else None
            raw = property_schema.get("default") if isinstance(property_schema, Mapping) else None
            if raw is None:
                continue
        if not isinstance(raw, str) or not raw.strip():
            return CallIntent(
                member=member,
                member_type=member_type,
                mutation=mutation,
                undecidable=True,
                reason=f"path argument '{name}' is not a non-empty string",
                arguments_digest=digest,
            )
        resolved = _resolve_path(raw, workspace_root)
        if resolved is None:
            return CallIntent(
                member=member,
                member_type=member_type,
                mutation=mutation,
                undecidable=True,
                reason=f"relative path '{raw}' has no workspace root",
                arguments_digest=digest,
            )
        paths.append(str(resolved))

    command = None
    command_base = ""
    command_sub = None
    working_dir = None
    if admission.contract == SHELL_CONTRACT and member == "execute_command":
        raw_command = arguments.get("command")
        if not isinstance(raw_command, str) or not raw_command.strip():
            return CallIntent(
                member=member,
                member_type=member_type,
                mutation=mutation,
                undecidable=True,
                reason="command member is missing a command string",
                arguments_digest=digest,
            )
        command_base, command_sub = normalize_command_entry(raw_command)
        command = raw_command
        raw_working_dir = arguments.get("working_dir")
        if isinstance(raw_working_dir, str) and raw_working_dir.strip():
            working_dir = raw_working_dir

    return CallIntent(
        member=member,
        member_type=member_type,
        paths=tuple(paths),
        command=command,
        command_base=command_base,
        command_sub=command_sub,
        working_dir=working_dir,
        mutation=mutation,
        arguments_digest=digest,
    )


def classify_member(
    definition: Mapping[str, Any],
    member: str,
    declared: PermissionFlags,
) -> tuple[tuple[str, ...], bool]:
    """由成员契约与声明推导必备能力与修改类属性。

    未登记后端的成员按修改类处理（fail-closed），由意图提取的不可判定分支
    在审查阶段拒绝。

    Args:
        definition: 已提交的能力定义面。
        member: 成员键。
        declared: 该成员的权限声明。

    Returns:
        ``(必备能力名, 是否修改类)``。
    """
    # 延迟到调用期导入：access 包的 __init__ 会反向引用启动物化层。
    from ghrah.ability.access.backends import admission_for

    admission = admission_for(definition, member)
    if admission is None:
        return (), True
    contract = admission.contract
    if member in FS_WRITE_MEMBERS:
        return ("fs_write",), True
    if contract == SHELL_CONTRACT:
        return ("shell_access",), True
    if contract == PYTHON_CONTRACT:
        required = tuple(name for name in _CAPABILITIES if getattr(declared, name))
        return required, True
    if contract in {CLUSTER_CONTRACT, MCP_CONTRACT}:
        return (), True
    if contract == CORE_CONTRACT:
        return (), False
    if contract == FS_CONTRACT:
        return (), member in FS_WRITE_MEMBERS
    return (), True
