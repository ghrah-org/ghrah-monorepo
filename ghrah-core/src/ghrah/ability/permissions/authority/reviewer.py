# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""纯函数式三态审查：硬不变量、模式、规则、默认与命令兜底。"""

from __future__ import annotations

import shlex
from collections.abc import Mapping
from dataclasses import replace
from pathlib import Path
from typing import Any

from ghrah.protocol.permission_control import (
    PermissionEffect,
    PermissionMode,
    PermissionPolicy,
    PermissionRule,
)

from ghrah.ability.paths import is_subpath
from ghrah.ability.permissions.authority.intent import extract_intent
from ghrah.ability.permissions.authority.model import (
    CallIntent,
    PermissionDecision,
    PermissionFacts,
    PermissionVerdict,
)
from ghrah.ability.permissions.authority.provider import PermissionPolicyProvider
from ghrah.ability.permissions.bash_classify_frontend import (
    classify_command_expression,
    iter_classified_segments,
)
from ghrah.ability.permissions.command_safety import (
    CommandSafetyCategory,
    CommandSafetyChecker,
    CommandSafetyVerdict,
)
from ghrah.ability.permissions.command_scope import (
    command_entry_covers,
    command_in_scope,
    parse_command_entry,
)
from ghrah.ability.permissions.fs_permissions import FSPermissionChecker
from ghrah.ability.permissions.shell_allow import ShellAllowLookup

__all__ = ["PermissionReviewer", "review"]


def _inside(path: str, roots: tuple[str, ...]) -> bool:
    """路径是否落在任一给出的根内。"""
    return any(is_subpath(path, root) for root in roots)


def _deny(reason: str, intent: CallIntent, facts: PermissionFacts) -> PermissionVerdict:
    """构造拒绝判定。"""
    return PermissionVerdict(
        decision=PermissionEffect.DENY,
        reason=reason,
        policy_revision=facts.policy_revision,
        arguments_digest=intent.arguments_digest,
    )


def _classify_command(facts: PermissionFacts, intent: CallIntent) -> CommandSafetyVerdict:
    """按有效范围分类命令，保留检查器给出的具体原因。"""
    checker = CommandSafetyChecker(
        require_approval=True,
        allowed_commands=facts.scope.allowed_commands,
        denied_commands=facts.scope.denied_commands,
        deny_out_of_scope=False,
        fs_checker=FSPermissionChecker(
            allowed_paths=(
                list(facts.scope.allowed_paths) if facts.scope.allowed_paths is not None else None
            ),
            workspace_root=facts.workspace_root,
            denied_paths=list(facts.scope.denied_paths) or None,
            require_approval=facts.scope.require_hitl,
            deny_all_paths=facts.scope.allowed_paths == (),
            read_only=(
                facts.scope.fs_read_only
                or not facts.scope.fs_write
                or facts.mode is PermissionMode.READ_ONLY
            ),
            sandbox_roots=facts.effective,
        ),
        workspace_root=facts.workspace_root,
    )
    if facts.safe_extra_commands or facts.safe_extra_sub_commands:
        checker.extend_safe_lists(
            extra_commands=facts.safe_extra_commands,
            extra_sub_commands=dict(facts.safe_extra_sub_commands),
        )
    return checker.check_command(
        intent.command or "",
        working_dir=intent.working_dir,
        shell_allow=[{"kind": kind, "key": key} for kind, key in facts.shell_allow],
    )


def _path_auto_approved(facts: PermissionFacts, path: str) -> bool:
    """路径是否落在声明的自动批准范围内。"""
    allowed = facts.scope.allowed_paths
    if allowed is None:
        return facts.workspace_root is not None and _inside(path, (facts.workspace_root,))
    return bool(allowed) and _inside(path, allowed)


def _rule_matches(
    rule: PermissionRule,
    facts: PermissionFacts,
    intent: CallIntent,
    command_entries: tuple[tuple[str, str | None], ...],
) -> bool:
    """规则的全部选择器须同时满足。"""
    match = rule.match
    if match.member is not None and match.member != intent.member:
        return False
    if match.path_prefix is not None:
        bases = (facts.workspace_root,) if facts.workspace_root else facts.effective
        targets = [str((Path(base) / match.path_prefix).resolve()) for base in bases]
        if not any(_inside(path, tuple(targets)) for path in intent.paths):
            return False
    if match.command_prefix is not None:
        accepted = [
            command_entry_covers(match.command_prefix, base, sub) for base, sub in command_entries
        ]
        # 一个允许规则必须覆盖整条表达式；限制规则命中任一段即生效。
        return (
            bool(accepted) and all(accepted)
            if rule.effect is PermissionEffect.ALLOW
            else any(accepted)
        )
    return True


def _hard_denial(
    facts: PermissionFacts, intent: CallIntent
) -> tuple[str, CommandSafetyCategory | None] | None:
    """检查不可被规则、模式或审批覆盖的不变量。"""
    if intent.undecidable:
        return f"cannot determine the call intent: {intent.reason}", None
    missing = [name for name in facts.required if not getattr(facts.scope, name)]
    if missing:
        return f"required capability is not granted: {', '.join(missing)}", None
    for path in intent.paths:
        if facts.ceiling and not _inside(path, facts.ceiling):
            return f"path is outside the deployment ceiling: {path}", None
        if not facts.effective or not _inside(path, facts.effective):
            return f"path is outside the effective granted roots: {path}", None
        if facts.scope.denied_paths and _inside(path, facts.scope.denied_paths):
            return f"path is explicitly denied: {path}", None
        if (
            intent.command is None
            and not facts.scope.require_hitl
            and not _path_auto_approved(facts, path)
        ):
            return f"path is outside the declared access scope with approval disabled: {path}", None
    category = None
    if intent.command is not None:
        if facts.confined_shell:
            if denied := facts.scope.denied_commands:
                expression = classify_command_expression(intent.command)
                segments = iter_classified_segments(expression)
                if (
                    expression.parse_warnings
                    or not segments
                    or any(
                        command_in_scope(denied, shlex.join(segment.argv)) for segment in segments
                    )
                ):
                    return "command conflicts with the declared Shell restrictions", None
            return None, None
        if facts.scope.denied_commands and command_in_scope(
            facts.scope.denied_commands, intent.command
        ):
            return f"command is explicitly denied: {intent.command}", None
        command_verdict = _classify_command(facts, intent)
        category = command_verdict.category
        if category is CommandSafetyCategory.DANGEROUS:
            return f"command is classified as dangerous: {command_verdict.reason}", category
        if not intent.command_base and category is not CommandSafetyCategory.SAFE:
            return "complex command has no safe classification", category
    return None, category


def _declaration_verdict(
    facts: PermissionFacts,
    intent: CallIntent,
    category: CommandSafetyCategory | None,
    *,
    legacy_compat: bool,
    approved: bool,
) -> PermissionVerdict:
    """按成员声明与兼容 flags 求值未命中规则时的默认判定。"""
    scope = facts.scope
    digest = intent.arguments_digest
    auto_approved = facts.auto_approved and legacy_compat

    def allow(reason: str) -> PermissionVerdict:
        return PermissionVerdict(
            PermissionEffect.ALLOW, reason, None, facts.policy_revision, None, digest
        )

    def ask(reason: str) -> PermissionVerdict:
        return PermissionVerdict(
            PermissionEffect.ASK, reason, None, facts.policy_revision, None, digest
        )

    def deny(reason: str) -> PermissionVerdict:
        return PermissionVerdict(
            PermissionEffect.DENY, reason, None, facts.policy_revision, None, digest
        )

    if intent.command is not None:
        if category is CommandSafetyCategory.SAFE:
            return allow("command is auto-approved")
        if approved:
            return allow("approval covers this exemptable command")
        if auto_approved:
            return allow("deployment auto-approves this member")
        if legacy_compat and not scope.require_hitl and not facts.require_approval_by_default:
            return deny("command requires approval but the deployment default disables it")
        if facts.confined_shell:
            return ask("confined Shell requires approval")
        return ask("command classification requires approval")

    if intent.paths:
        if all(_path_auto_approved(facts, path) for path in intent.paths):
            return allow("paths are inside the auto-approved scope")
        if approved:
            return allow("approval covers this call's paths")
        if scope.require_hitl and not auto_approved:
            return ask("path is outside the auto-approved scope")
        return deny("path is outside the auto-approved scope")

    if approved:
        return allow("approval covers this call")
    if auto_approved:
        return allow("deployment auto-approves this member")
    if scope.require_hitl:
        return ask("member declaration requires approval")
    return allow("member declaration has no approval requirement")


def review(
    facts: PermissionFacts,
    policy: PermissionPolicy,
    intent: CallIntent,
    *,
    legacy_compat: bool = False,
    approved: bool = False,
) -> PermissionVerdict:
    """对一次调用求值三态判定，并保证 ``read_only`` 不产生 ``ASK``。

    求值顺序固定为：硬不变量 → 模式 → 规则 → 默认 → 命令兜底。函数不读写
    数据库、不发起审批、不执行效果；``approved`` 只表示本次调用的审批已经
    通过，用于消解可豁免的 ``ASK``，不影响任何 ``DENY``。

    ``read_only`` 不提供审批开口：命令按既有 shell 分析器分类，``SAFE`` 与
    ``standard`` 一致放行，需要审批的命令与规则产生的 ``ASK`` 一律折成
    ``DENY``；非命令的修改类成员直接拒绝。

    Args:
        facts: 本次调用钉住的事实。
        policy: 本次调用钉住的策略。
        intent: 从调用提取的意图。
        legacy_compat: 是否参与旧部署 flags 的兼容求值。
        approved: 本次调用是否已获得人工批准。

    Returns:
        三态判定及原因。
    """
    verdict = _evaluate(facts, policy, intent, legacy_compat=legacy_compat, approved=approved)
    if verdict.decision is PermissionEffect.ASK and facts.mode is PermissionMode.READ_ONLY:
        return PermissionVerdict(
            decision=PermissionEffect.DENY,
            reason=f"read_only mode does not request approval: {verdict.reason}",
            matched_rule_id=verdict.matched_rule_id,
            policy_revision=verdict.policy_revision,
            arguments_digest=verdict.arguments_digest,
        )
    return verdict


def _evaluate(
    facts: PermissionFacts,
    policy: PermissionPolicy,
    intent: CallIntent,
    *,
    legacy_compat: bool,
    approved: bool,
) -> PermissionVerdict:
    """按固定顺序求值，返回未折叠的三态判定。"""
    hard, category = _hard_denial(facts, intent)
    if hard is not None:
        return _deny(hard, intent, facts)

    mode = facts.mode
    # 命令按既有 shell 分析器分类：SAFE 与 standard 一致放行，需审批的调用
    # 由外层折叠成 DENY。非命令成员仍按成员级是否修改直接拒绝。
    if mode is PermissionMode.READ_ONLY and intent.command is None and intent.mutation:
        return _deny("read_only mode denies mutation calls", intent, facts)
    if mode is PermissionMode.FULL_ACCESS:
        return PermissionVerdict(
            decision=PermissionEffect.ALLOW,
            reason="full_access mode exempts rules and default approval",
            policy_revision=facts.policy_revision,
            arguments_digest=intent.arguments_digest,
        )

    command_entries: tuple[tuple[str, str | None], ...] = ()
    if intent.command is not None and any(rule.match.command_prefix for rule in policy.rules):
        segments = iter_classified_segments(classify_command_expression(intent.command))
        parsed = [parse_command_entry(shlex.join(segment.argv)) for segment in segments]
        if any(entry.ambiguous for entry in parsed):
            return _deny("cannot match all command segments against policy", intent, facts)
        command_entries = tuple((entry.base, entry.sub) for entry in parsed)
    for rule in policy.rules:
        if not _rule_matches(rule, facts, intent, command_entries):
            continue
        effect = rule.effect
        if effect is PermissionEffect.ASK and approved:
            effect = PermissionEffect.ALLOW
        return PermissionVerdict(
            decision=effect,
            reason=f"matched permission rule '{rule.id}'",
            matched_rule_id=rule.id,
            policy_revision=facts.policy_revision,
            arguments_digest=intent.arguments_digest,
        )

    if policy.default == "deny":
        return _deny("policy default denies calls without a matching rule", intent, facts)
    return _declaration_verdict(
        facts,
        intent,
        category,
        legacy_compat=legacy_compat,
        approved=approved,
    )


class PermissionReviewer:
    """把装配期事实、策略提供者与意图提取粘合成可执行的审查入口。

    Args:
        definition: 已提交的能力定义面。
        member: 成员键。
        facts: 装配期捕获的静态事实（模式与修订在首审时钉住）。
        provider: 按 Agent 读取策略的提供者。
        enforce: 是否决定实际行为；``shadow`` 为假。
        member_type: 成员类型。
    """

    def __init__(
        self,
        *,
        definition: Mapping[str, Any],
        member: str,
        facts: PermissionFacts,
        provider: PermissionPolicyProvider,
        enforce: bool,
        member_type: str = "operation",
        shell_allow_lookup: ShellAllowLookup | None = None,
    ) -> None:
        self._definition = definition
        self._member = member
        self._facts = facts
        self._provider = provider
        self._enforce = enforce
        self._member_type = member_type
        self._shell_allow_lookup = shell_allow_lookup

    @property
    def enforce(self) -> bool:
        """审查层是否决定实际行为。"""
        return self._enforce

    @property
    def member(self) -> str:
        """本审查器固定的成员键。"""
        return self._member

    def _intent(self, facts: PermissionFacts, arguments: Mapping[str, Any]) -> CallIntent:
        """用钉住的事实提取意图。"""
        return extract_intent(
            self._definition,
            self._member,
            arguments,
            workspace_root=facts.workspace_root,
            mutation=facts.mutation,
            member_type=self._member_type,
        )

    async def begin(self, call: Any) -> PermissionDecision:
        """首审：钉住策略修订并给出判定。

        Args:
            call: 本次调用的值对象（读取 ``arguments``）。

        Returns:
            携带钉住快照的判定。
        """
        snapshot = await self._provider.pin()
        facts = replace(
            self._facts,
            mode=snapshot.policy.mode,
            policy_revision=snapshot.revision,
        )
        intent = self._intent(facts, call.arguments)
        if (
            intent.command is not None
            and not facts.confined_shell
            and not snapshot.explicit
            and self._shell_allow_lookup
        ):
            entries = await self._shell_allow_lookup()
            facts = replace(
                facts, shell_allow=tuple((entry["kind"], entry["key"]) for entry in entries)
            )
        verdict = review(
            facts,
            snapshot.policy,
            intent,
            legacy_compat=not snapshot.explicit,
        )
        return PermissionDecision(
            facts=facts,
            policy=snapshot.policy,
            intent=intent,
            verdict=verdict,
            legacy_compat=not snapshot.explicit,
            enforce=self._enforce,
        )

    def re_review(
        self,
        decision: PermissionDecision,
        *,
        approved: bool = False,
        arguments: Mapping[str, Any] | None = None,
    ) -> PermissionDecision:
        """沿用同一快照重新审查；``arguments`` 变化时重新提取意图。

        Args:
            decision: 首审钉住的结果。
            approved: 本次调用是否已获人工批准。
            arguments: 新参数；``None`` 表示沿用首审参数。

        Returns:
            更新后的判定，快照与修订不变。
        """
        intent = decision.intent
        if arguments is not None:
            intent = self._intent(decision.facts, arguments)
        verdict = review(
            decision.facts,
            decision.policy,
            intent,
            legacy_compat=decision.legacy_compat,
            approved=approved,
        )
        return replace(decision, intent=intent, verdict=verdict)
