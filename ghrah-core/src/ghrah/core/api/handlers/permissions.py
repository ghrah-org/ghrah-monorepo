# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""权限管理只读查询与逐调用试算。"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from typing import Any

from ghrah.protocol.ability_tree import EmptyTreeRequest
from ghrah.protocol.interface import Handler
from ghrah.protocol.permission_control import (
    PermissionEffect,
    PermissionExplainView,
    PermissionPresetsView,
)

from ghrah.ability.access.backends import file_member_paths
from ghrah.ability.execution.directory import WorkingDirectoryError, prepare_working_paths
from ghrah.ability.execution.invocation import OperationCall
from ghrah.ability.execution.shell import ConfinedShellRunner
from ghrah.ability.loading.ability_schema import AbilityIdentity
from ghrah.ability.permissions.authority.intent import permission_facts, with_working_roots
from ghrah.ability.permissions.authority.model import deployment_roots
from ghrah.ability.permissions.authority.presets import permission_presets
from ghrah.ability.permissions.authority.provider import PermissionPolicyProvider
from ghrah.ability.permissions.authority.reviewer import PermissionReviewer
from ghrah.ability.permissions.scope import resolve_effective_permission
from ghrah.core.agents.assembly import snapshot_member_permissions
from ghrah.core.api.interfaces import PermissionExplainCommand
from ghrah.core.read.ability import AbilityReadStore
from ghrah.core.read.agent_config import AgentConfigReadStore
from ghrah.manifest.types import PermissionFlags

__all__ = ["make_permission_handlers", "presets"]


async def presets(_: EmptyTreeRequest) -> PermissionPresetsView:
    """返回 Core 定义的基本档位。"""
    return permission_presets()


def make_permission_handlers(
    abilities: AbilityReadStore, config: AgentConfigReadStore
) -> dict[str, Handler]:
    """构造权限分组处理器。

    Args:
        abilities: 关系库只读适配层。
        config: 部署配置读取器。

    Returns:
        能力名到处理器的映射。
    """

    async def explain(request: PermissionExplainCommand) -> PermissionExplainView:
        return await _explain(request, abilities, config)

    return {"permissions.presets": presets, "permissions.explain": explain}


async def _explain(
    request: PermissionExplainCommand,
    abilities: AbilityReadStore,
    config: AgentConfigReadStore,
) -> PermissionExplainView:
    """按工具绑定解析成员并用同一审查器试算，不执行效果也不发审批。"""
    deployment = config.deployment()
    policy_view, target = await abilities.permission_target(
        agent_id=request.agent_id, tool_name=request.tool_name
    )
    revision = policy_view.revision

    def deny(reason: str) -> PermissionExplainView:
        return PermissionExplainView(
            decision=PermissionEffect.DENY,
            reason=reason,
            policy_revision=revision,
        )

    if target is None:
        return deny(f"unknown tool binding '{request.tool_name}'")
    member = target.member
    scoped_shell = member == "execute_command" and bool(target.shell_write_roots)
    if scoped_shell and not isinstance(deployment.command_runner, ConfinedShellRunner):
        return deny("Shell write grants require a confined Shell backend")
    definition = target.definition
    operation = definition.get("operations", {})
    member_definition: Any = operation.get(member) if isinstance(operation, Mapping) else None
    if not isinstance(member_definition, Mapping) or not member_definition.get("expose", True):
        return deny(f"unknown member '{member}'")

    declared = PermissionFlags.model_validate(member_definition.get("permissions") or {})
    requested = None
    if deployment.agent_instances_path:
        async with config.instances(read_only=True) as instances:
            record = await instances.get(request.agent_id) if instances is not None else None
        if record is None:
            return deny("agent instance snapshot is unavailable")
        identity = AbilityIdentity.model_validate(definition["identity"])
        requested = snapshot_member_permissions(record.members, identity, member)
    arguments = dict(request.arguments)
    base = deployment.workspace_root
    ceiling = deployment_roots(base, deployment.ability_filesystem_roots)
    call = OperationCall(arguments=arguments)
    fields = file_member_paths(definition, member)
    try:
        directory = await config.working_directory(request.agent_id) if fields else None
        if directory is not None:
            base = str(directory.path) if directory.path is not None else None
            call = await prepare_working_paths(
                directory,
                call,
                fields=fields,
                schema=member_definition.get("input_schema", {}),
                ceiling=ceiling,
                shell=member == "execute_command",
            )
        elif member == "execute_command" and arguments.get("working_dir") is None:
            arguments["working_dir"] = await deployment.command_working_dir()
    except WorkingDirectoryError as error:
        return deny(str(error))
    scope = resolve_effective_permission(
        declared,
        requested,
        workspace_root=deployment.workspace_root,
    )
    if directory is not None:
        scope = with_working_roots(scope, target.roots, ceiling)
    facts = permission_facts(
        definition,
        member,
        declared,
        scope,
        grant=target.roots,
        workspace_root=base,
        filesystem_roots=ceiling,
        auto_approved=member in deployment.auto_approve_abilities,
        require_approval_by_default=deployment.require_approval_by_default,
        safe_extra_commands=deployment.safe_extra_commands,
        safe_extra_sub_commands=deployment.safe_extra_sub_commands,
    )

    if scoped_shell and deployment.permission_authority == "v2":
        facts = replace(facts, confined_shell=True)

    async def load_policy():
        return policy_view

    reviewer = PermissionReviewer(
        definition=definition,
        member=member,
        facts=facts,
        provider=PermissionPolicyProvider(load_policy),
        enforce=False,
        shell_allow_lookup=deployment.shell_allow_lookup,
    )
    verdict = (await reviewer.begin(call)).verdict
    return PermissionExplainView(
        decision=verdict.decision,
        reason=verdict.reason,
        policy_revision=revision,
        matched_rule_id=verdict.matched_rule_id,
    )
