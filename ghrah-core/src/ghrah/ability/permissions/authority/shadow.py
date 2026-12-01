# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""影子比较：把旧权限判定映射成三态，并与新审查结果对照记录。"""

from __future__ import annotations

import json
import logging
from dataclasses import asdict, dataclass
from typing import TYPE_CHECKING, Any

from ghrah.protocol.permission_control import PermissionEffect

from ghrah.ability.execution.hooks import HookResult
from ghrah.ability.permissions.command_safety import CommandSafetyCategory

if TYPE_CHECKING:
    from ghrah.ability.execution.invocation import OperationCall

__all__ = [
    "ShadowComparison",
    "compare",
    "effect_of_access_status",
    "effect_of_command_category",
    "effect_of_hook_result",
]

logger = logging.getLogger(__name__)

_DIVERGENCE_PREFIX = "permission_authority.shadow.divergence"


@dataclass(frozen=True)
class ShadowComparison:
    """一次调用的新旧判定对照。

    Attributes:
        agent: Agent 显示名（旧路径的执行器身份）。
        member: 成员键。
        tool_call_id: 模型调用标识。
        old_effect: 旧 Hook 路径折算出的三态；无 Hook 时为 ``None``。
        new_effect: 新审查层的三态。
        policy_revision: 新审查钉住的策略修订。
        reason: 新审查的原因。
        old_message: 旧 Hook 的拦截/审批说明。
        routed: 旧 Hook 是否把调用路由到其它成员。
        diverged: 两侧三态是否不一致。
    """

    agent: str
    member: str
    tool_call_id: str
    old_effect: PermissionEffect | None
    new_effect: PermissionEffect
    policy_revision: int
    reason: str
    old_message: str | None = None
    routed: bool = False
    diverged: bool = False


def effect_of_hook_result(result: HookResult | None) -> PermissionEffect:
    """把旧 PRE_EXECUTE Hook 的合并结果折算成三态。

    ``None`` 与继续执行都表示旧路径没有权限拦截；需要审批是 ``ASK``；其余
    停止是 ``DENY``。
    """
    if result is None or result.should_continue:
        return PermissionEffect.ALLOW
    if result.requires_hitl:
        return PermissionEffect.ASK
    return PermissionEffect.DENY


def effect_of_access_status(allowed: bool, status: str | None) -> PermissionEffect:
    """把旧检查器的 ``(allowed, status)`` 折算成三态。"""
    if not allowed:
        return PermissionEffect.DENY
    if status == "pending":
        return PermissionEffect.ASK
    return PermissionEffect.ALLOW


def effect_of_command_category(category: CommandSafetyCategory) -> PermissionEffect:
    """把命令安全分类折算成三态。"""
    if category is CommandSafetyCategory.SAFE:
        return PermissionEffect.ALLOW
    if category is CommandSafetyCategory.REQUIRE_HITL:
        return PermissionEffect.ASK
    return PermissionEffect.DENY


def compare(
    *,
    agent: str,
    call: Any,
    decision: Any,
    hook_result: HookResult | None,
) -> ShadowComparison:
    """对照一次调用的旧 Hook 结果与新审查判定。

    Args:
        agent: Agent 显示名。
        call: 本次调用的值对象。
        decision: 新审查钉住的结果。
        hook_result: PRE_EXECUTE Hook 的合并结果；无 Hook 为 ``None``。

    Returns:
        新旧判定对照；旧路径路由到其它成员时标记 ``routed``，不视为分歧。
    """
    old_effect = effect_of_hook_result(hook_result)
    routed = hook_result is not None and hook_result.route_to is not None
    new_effect = decision.verdict.decision
    diverged = not routed and old_effect is not new_effect
    return ShadowComparison(
        agent=agent,
        member=call.member.member,
        tool_call_id=call.tool_call_id,
        old_effect=old_effect,
        new_effect=new_effect,
        policy_revision=decision.verdict.policy_revision,
        reason=decision.verdict.reason,
        old_message=hook_result.message if hook_result is not None else None,
        routed=routed,
        diverged=diverged,
    )


def record_sample(call: OperationCall, stage: str, **fields: Any) -> None:
    """记录可按受信身份汇总的样本，不写入调用参数。"""
    logger.info(
        "permission_authority.shadow.sample %s",
        json.dumps(
            {
                "identity": asdict(call.identity),
                "member": call.member.member,
                "tool_call_id": call.tool_call_id,
                "stage": stage,
                **fields,
            },
            ensure_ascii=False,
            sort_keys=True,
        ),
    )


def record(call: OperationCall, comparison: ShadowComparison) -> None:
    """记录影子样本，另为判定有分歧的调用附上原因。"""
    record_sample(
        call,
        "routed" if comparison.routed else "compared",
        old_effect=comparison.old_effect,
        new_effect=comparison.new_effect,
        policy_revision=comparison.policy_revision,
        diverged=comparison.diverged,
    )
    if not comparison.diverged:
        return
    payload = asdict(comparison)
    payload["identity"] = asdict(call.identity)
    logger.warning(
        "%s %s", _DIVERGENCE_PREFIX, json.dumps(payload, ensure_ascii=False, sort_keys=True)
    )
