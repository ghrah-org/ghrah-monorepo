# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""Manifest 物化：ResolvedAbility → Ability 实例（对齐独立库 runner 范式）。

将 ``ManifestResolver.resolve`` 产出的 ``ResolvedAgent`` 直接物化为
``Ability`` 列表，不经 wire DTO（``AbilityDefinitionPayload``）往返——
CoreUnit 与 ManifestStore 同进程，无需序列化成 wire 格式再反序列化回来。

行为基准：``ghrah-core/examples/agents_manifest/runner.py`` 的
``_instantiate_ability`` + ``_make_permission_checker``。
``ResolvedAbility.permissions``（``PermissionFlags``）直接喂
``FSPermissionChecker``，无 ``PermissionFlags → params dict → 再重建``
的往返。

非 builtin 能力（``implementation.type != "builtin"`` 或无 ``handler``）
跳过 + warning（保留 subject 侧物化器宽松语义，区别于独立库 runner 的
``raise ValueError``——避免一个非 builtin 中断整个 spawn）。

HITL 接线（通用分支）：FS/command 分支之外的 ability，若 manifest 声明
``permissions.require_hitl=True``，经 ``_HITLRequiredAbility`` 包装挂
PRE_EXECUTE HITL hook——否则该声明会被兜底分支裸实例化**静默忽略**
（纸面门禁）。优先级链与 FS/command 分支一致：
``auto_approve > manifest require_hitl > 兜底默认``。
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from ghrah.ability.execution.shell import ConfinedShellRunner
from ghrah.ability.kinds import FS_ABILITY_TYPES
from ghrah.ability.loading.ability_catalog import create_ability
from ghrah.ability.permissions.authority.model import intersect_roots
from ghrah.ability.permissions.command_safety import (
    CommandApprovalHook,
    CommandSafetyChecker,
)
from ghrah.ability.permissions.fs_permissions import AccessApprovalHook, FSPermissionChecker
from ghrah.ability.permissions.hitl import (
    HITLApprovalHook,
    HITLRequiredAbility,
    PermissionDeniedAbility,
)
from ghrah.ability.permissions.scope import EffectivePermission, resolve_effective_permission
from ghrah.ability.permissions.shell_allow import ShellAllowLookup
from ghrah.core.ability_protocol import AbilityProtocol
from ghrah.manifest.resolver import ResolvedAbility

__all__ = [
    "instantiate_resolved_abilities",
]


logger = logging.getLogger(__name__)

_REQUIRED_PERMISSION = {
    "write_file": "fs_write",
    "edit_file": "fs_write",
    "delete_file": "fs_write",
    "move_file": "fs_write",
    "execute_command": "shell_access",
}


# 向后兼容别名：原私有实现已提取为内核共享件（ghrah.ability.permissions.hitl），
# 行为不变：HITL 闸门写成独立可复用件）。
_HITLApprovalHook = HITLApprovalHook
_HITLRequiredAbility = HITLRequiredAbility


def instantiate_resolved_abilities(
    resolved_abilities: list[ResolvedAbility],
    *,
    workspace_root: str | None,
    auto_approve_abilities: tuple[str, ...] = (),
    require_approval_by_default: bool = True,
    command_runner: Any = None,
    safe_extra_commands: tuple[str, ...] = (),
    safe_extra_sub_commands: tuple[tuple[str, tuple[str, ...]], ...] = (),
    permission_scopes: Mapping[str, EffectivePermission] | None = None,
    shell_cwd_provider: Any = None,
    shell_allow_lookup: ShellAllowLookup | None = None,
    permission_hooks: bool = True,
    shell_write_roots: tuple[str, ...] = (),
) -> list[AbilityProtocol]:
    """ResolvedAbility → Ability 实例列表（对齐独立库 runner 范式）。

    权限经 ``resolve_fs_permission_paths`` 解析 ``{{workspace}}`` 模板后
    直接喂 ``FSPermissionChecker``（不经 params dict 往返）。

    HITL 覆盖层（与 ``_create_ability_from_def`` 同语义，平移自 subject
    侧旧 HITLPolicy 覆盖层）：决策优先级
    ``auto_approve > manifest require_hitl > 兜底默认``。

    Args:
        resolved_abilities: ``ManifestResolver.resolve`` 产出的已解析能力列表
        workspace_root: 工作区根目录（模板基准 + 路径解析基准），
            None 表示不限制
        auto_approve_abilities: HITL 运行时覆盖层——强制放行的能力名白名单
        require_approval_by_default: manifest 未声明审批要求时的兜底策略
        command_runner: execute_command 能力的命令执行器注入
            （None = standalone 直跑 subprocess）
        safe_extra_commands: 部署方追加的基础命令 safe 白名单（并集合并）
        safe_extra_sub_commands: 部署方追加的子命令 safe 白名单（并集合并）
        permission_scopes: 按成员全名给出的有效权限范围；提供时不再从
            ``ResolvedAbility.permissions`` 推导（启动核定把包声明与模板
            声明合并后传给物化层）
        shell_allow_lookup: 每次命令检查前读取当前项目 Shell 记忆的函数
        permission_hooks: 是否挂载旧权限 Hook；``permission_authority=v2`` 时不挂

    Returns:
        已实例化的 Ability 列表（非 builtin 已跳过 + warning）
    """
    scopes = permission_scopes or {}
    abilities: list[AbilityProtocol] = []
    for ra in resolved_abilities:
        handler = ra.implementation.handler
        if ra.implementation.type != "builtin" or not handler:
            logger.warning(
                "Skipping non-builtin ability '%s' (type=%s) in manifest spawn",
                ra.ability_name,
                ra.implementation.type,
            )
            continue
        effective = scopes.get(ra.ability_name) or resolve_effective_permission(
            ra.declared_permissions or ra.permissions,
            ra.requested_permissions,
            workspace_root=workspace_root,
        )
        ability = _instantiate_ability(
            ra,
            handler=handler,
            workspace_root=workspace_root,
            scope=effective,
            auto_approved=handler in auto_approve_abilities,
            require_approval_by_default=require_approval_by_default,
            command_runner=command_runner,
            safe_extra_commands=safe_extra_commands,
            safe_extra_sub_commands=safe_extra_sub_commands,
            shell_cwd_provider=shell_cwd_provider,
            shell_allow_lookup=shell_allow_lookup,
            permission_hooks=permission_hooks,
            shell_write_roots=shell_write_roots,
        )
        required = _REQUIRED_PERMISSION.get(handler)
        if permission_hooks and required is not None and not getattr(effective, required):
            reason = (
                "Permission denied: read-only filesystem"
                if effective.fs_read_only and required == "fs_write"
                else f"Permission denied: {required} is disabled"
            )
            ability = PermissionDeniedAbility(ability, reason)
        abilities.append(ability)
    return abilities


def _instantiate_ability(
    ra: ResolvedAbility,
    *,
    handler: str,
    workspace_root: str | None,
    scope: EffectivePermission | None,
    auto_approved: bool,
    require_approval_by_default: bool,
    command_runner: Any,
    safe_extra_commands: tuple[str, ...] = (),
    safe_extra_sub_commands: tuple[tuple[str, tuple[str, ...]], ...] = (),
    shell_cwd_provider: Any = None,
    shell_allow_lookup: ShellAllowLookup | None = None,
    permission_hooks: bool = True,
    shell_write_roots: tuple[str, ...] = (),
) -> AbilityProtocol:
    """单个 ResolvedAbility → Ability（对齐 runner._instantiate_ability）。"""
    permissions = ra.permissions

    if handler == "conversation":
        return create_ability("conversation")

    if handler == "end_task":
        return create_ability("end_task", mode="toolcall")

    if handler in FS_ABILITY_TYPES:
        checker = _make_fs_permission_checker(
            permissions,
            workspace_root=workspace_root,
            scope=scope,
            auto_approved=auto_approved and permission_hooks,
        )
        params: dict[str, Any] = {"permission_checker": checker}
        # Hook 同时负责在审批之前执行硬拒绝；效果处继续复核同一检查器。
        # v2 由内核审查阶段负责判定，效果侧检查器保留。
        if permission_hooks:
            params["hooks"] = [AccessApprovalHook(checker)]
        return create_ability(handler, **params)

    if handler == "execute_command":
        command_checker, hooks = _make_command_approval(
            permissions,
            workspace_root=workspace_root,
            scope=scope,
            auto_approved=auto_approved and permission_hooks,
            require_approval_by_default=require_approval_by_default or not permission_hooks,
            command_runner=command_runner,
            safe_extra_commands=safe_extra_commands,
            safe_extra_sub_commands=safe_extra_sub_commands,
            shell_allow_lookup=shell_allow_lookup,
        )
        params: dict[str, Any] = {
            "command_checker": command_checker,
            "shell_allow_lookup": shell_allow_lookup,
        }
        if permission_hooks:
            params["hooks"] = hooks
        if command_runner is not None:
            params["command_runner"] = command_runner
        if isinstance(command_runner, ConfinedShellRunner) and scope is not None:
            read_roots = scope.sandbox_roots or ()
            if scope.allowed_paths is not None:
                read_roots = (
                    intersect_roots(read_roots, scope.allowed_paths) if scope.allowed_paths else ()
                )
            params["shell_read_roots"] = read_roots
            params["shell_denied_paths"] = scope.denied_paths
            if not scope.fs_read_only:
                params["shell_write_roots"] = tuple(
                    root
                    for root in shell_write_roots
                    if any(Path(root).is_relative_to(read_root) for read_root in read_roots)
                )
        if shell_cwd_provider is not None:
            params["shell_cwd_provider"] = shell_cwd_provider
        return create_ability("execute_command", **params)

    ability = create_ability(handler)
    # 通用 HITL 接线：非 FS/非 command ability 的 require_hitl 声明必须
    # 实际生效——裸实例化会静默忽略该声明（纸面门禁）。
    if (
        permission_hooks
        and not auto_approved
        and bool(scope.require_hitl if scope else permissions.require_hitl)
    ):
        return _HITLRequiredAbility(
            ability,
            ability_name=handler,
            reason=f"manifest requires HITL approval for '{handler}'",
        )
    return ability


def _make_fs_permission_checker(
    permissions: Any,
    *,
    workspace_root: str | None,
    scope: EffectivePermission | None,
    auto_approved: bool,
) -> FSPermissionChecker:
    """有效权限范围 → FSPermissionChecker。

    ``allowed_paths`` 是自动批准范围；工作区是硬沙盒（沙盒外审批也不放行）。
    ``allow_paths`` 为空元组表示“声明了范围但交集为空”，必须与“未声明”
    （``None``）区分。
    """
    effective = scope or resolve_effective_permission(permissions, workspace_root=workspace_root)
    allowed_paths = list(effective.allowed_paths) if effective.allowed_paths is not None else None
    denied_paths = list(effective.denied_paths) or None
    if auto_approved:
        require_approval = False
    else:
        # FS 分支已触发即视为显式声明 require_hitl（对齐 _create_ability_from_def：
        # FS 分支内 require_hitl 作显式值，默认 False）；
        # auto_approve > 声明 require_hitl > 兜底默认
        require_approval = bool(effective.require_hitl)
    return FSPermissionChecker(
        allowed_paths=allowed_paths,
        workspace_root=workspace_root,
        denied_paths=denied_paths,
        require_approval=require_approval,
        deny_all_paths=effective.allowed_paths == (),
        read_only=effective.fs_read_only or not effective.fs_write,
        sandbox_roots=effective.sandbox_roots,
    )


def _make_command_approval(
    permissions: Any,
    *,
    workspace_root: str | None,
    scope: EffectivePermission | None,
    auto_approved: bool,
    require_approval_by_default: bool,
    command_runner: Any,
    safe_extra_commands: tuple[str, ...] = (),
    safe_extra_sub_commands: tuple[tuple[str, tuple[str, ...]], ...] = (),
    shell_allow_lookup: ShellAllowLookup | None = None,
) -> tuple[CommandSafetyChecker, list[CommandApprovalHook]]:
    """execute_command 审批构造（对齐 _create_ability_from_def 的 execute_command 分支）。"""
    effective = scope or resolve_effective_permission(permissions, workspace_root=workspace_root)
    if auto_approved:
        require_approval = False
    else:
        require_approval = bool(effective.require_hitl) or require_approval_by_default
    fs_checker = None
    if effective.fs_write and not effective.fs_read_only:
        fs_checker = _make_fs_permission_checker(
            permissions,
            workspace_root=workspace_root,
            scope=effective,
            auto_approved=auto_approved,
        )
    command_checker = CommandSafetyChecker(
        require_approval=require_approval,
        allowed_commands=effective.allowed_commands,
        denied_commands=effective.denied_commands,
        deny_out_of_scope=not auto_approved,
        fs_checker=fs_checker,
        workspace_root=workspace_root,
    )
    # 部署方 safe 白名单扩展（只增不减，与内置并集）
    if safe_extra_commands or safe_extra_sub_commands:
        sub_map = dict(safe_extra_sub_commands) if safe_extra_sub_commands else None
        command_checker.extend_safe_lists(
            extra_commands=safe_extra_commands,
            extra_sub_commands=sub_map,
        )
    return command_checker, [
        CommandApprovalHook(command_checker, shell_allow_lookup=shell_allow_lookup)
    ]
