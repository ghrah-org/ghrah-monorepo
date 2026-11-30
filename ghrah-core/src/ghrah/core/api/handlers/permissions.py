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
    PermissionPolicy,
    PermissionPresetsView,
)

from ghrah.ability.permissions.authority.intent import classify_member, extract_intent
from ghrah.ability.permissions.authority.model import (
    PermissionFacts,
    deployment_roots,
    intersect_roots,
)
from ghrah.ability.permissions.authority.presets import permission_presets
from ghrah.ability.permissions.authority.reviewer import review
from ghrah.ability.permissions.scope import resolve_effective_permission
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
    policy_view = await abilities.permission_policy(agent_id=request.agent_id)
    policy = policy_view.policy or PermissionPolicy()
    revision = policy_view.revision

    def deny(reason: str) -> PermissionExplainView:
        return PermissionExplainView(
            decision=PermissionEffect.DENY,
            reason=reason,
            policy_revision=revision,
        )

    target = await abilities.permission_target(
        agent_id=request.agent_id, tool_name=request.tool_name
    )
    if target is None:
        return deny(f"unknown tool binding '{request.tool_name}'")
    binding = target["binding"]
    grant = target["grant"]
    definition = target["definition"]
    operation = definition.get("operations", {})
    member_definition: Any = (
        operation.get(binding.member) if isinstance(operation, Mapping) else None
    )
    if not isinstance(member_definition, Mapping):
        return deny(f"unknown member '{binding.member}'")

    declared = PermissionFlags.model_validate(member_definition.get("permissions") or {})
    scope = resolve_effective_permission(
        declared,
        None,
        workspace_root=deployment.workspace_root,
    )
    ceiling = deployment_roots(deployment.workspace_root, deployment.ability_filesystem_roots)
    granted = tuple(grant.roots)
    required, mutation = classify_member(definition, binding.member, declared)
    facts = replace(
        PermissionFacts(
            ceiling=ceiling,
            grant=granted,
            effective=intersect_roots(granted, ceiling),
            scope=scope,
            workspace_root=deployment.workspace_root,
            required=required,
            mutation=mutation,
            auto_approved=binding.member in deployment.auto_approve_abilities,
            require_approval_by_default=deployment.require_approval_by_default,
            safe_extra_commands=deployment.safe_extra_commands,
            safe_extra_sub_commands=deployment.safe_extra_sub_commands,
        ),
        mode=policy.mode,
        policy_revision=revision,
    )
    intent = extract_intent(
        definition,
        binding.member,
        request.arguments,
        workspace_root=deployment.workspace_root,
        mutation=mutation,
    )
    verdict = review(
        facts,
        policy,
        intent,
        legacy_compat=policy_view.policy is None,
    )
    return PermissionExplainView(
        decision=verdict.decision,
        reason=verdict.reason,
        policy_revision=revision,
        matched_rule_id=verdict.matched_rule_id,
    )
