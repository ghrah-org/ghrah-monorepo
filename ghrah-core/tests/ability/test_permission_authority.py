# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""权限审查层：意图提取、三态求值、策略缓存与兼容基线。"""

from __future__ import annotations

from pathlib import Path

from ghrah.protocol.permission_control import (
    PermissionEffect,
    PermissionMode,
    PermissionPolicy,
    PermissionPolicyView,
    PermissionRule,
)

from ghrah.ability.loading.ability_catalog import load_definition
from ghrah.ability.permissions.authority.intent import classify_member, extract_intent
from ghrah.ability.permissions.authority.model import (
    PermissionFacts,
    arguments_digest,
    intersect_roots,
)
from ghrah.ability.permissions.authority.provider import PermissionPolicyProvider
from ghrah.ability.permissions.authority.reviewer import PermissionReviewer, review
from ghrah.ability.permissions.scope import EffectivePermission
from ghrah.manifest.types import PermissionFlags


def _definition(container: str) -> dict:
    return load_definition(container).model_dump(mode="json")


def _facts(
    root: Path,
    *,
    scope: EffectivePermission | None = None,
    mode: PermissionMode = PermissionMode.NORMAL,
    mutation: bool = True,
    required: tuple[str, ...] = (),
    auto_approved: bool = False,
    require_approval_by_default: bool = True,
    revision: int = 3,
) -> PermissionFacts:
    base = str(root.resolve())
    return PermissionFacts(
        ceiling=(base,),
        grant=(base,),
        effective=(base,),
        scope=scope or EffectivePermission(fs_write=True),
        mode=mode,
        policy_revision=revision,
        workspace_root=base,
        required=required,
        mutation=mutation,
        auto_approved=auto_approved,
        require_approval_by_default=require_approval_by_default,
    )


def _write_intent(root: Path, path: Path, *, mutation: bool = True):
    return extract_intent(
        _definition("fs"),
        "write_file",
        {"file_path": str(path)},
        workspace_root=str(root),
        mutation=mutation,
    )


def _command_intent(root: Path, command: str):
    return extract_intent(
        _definition("shell"),
        "execute_command",
        {"command": command, "working_dir": str(root)},
        workspace_root=str(root),
        mutation=True,
    )


def test_intent_extracts_filesystem_paths_and_required_capabilities(tmp_path: Path) -> None:
    """文件成员提取绝对路径，分类出修改类与必备能力。"""
    target = tmp_path / "note.txt"
    intent = _write_intent(tmp_path, target)
    assert intent.undecidable is False
    assert intent.paths == (str(target.resolve()),)
    assert intent.mutation is True
    required, mutation = classify_member(
        _definition("fs"), "write_file", PermissionFlags(fs_write=True)
    )
    assert required == ("fs_write",)
    assert mutation is True
    _, read_mutation = classify_member(_definition("fs"), "read_file", PermissionFlags())
    assert read_mutation is False


def test_intent_extracts_command_and_working_dir(tmp_path: Path) -> None:
    """命令成员归一化命令入口并保留工作目录。"""
    intent = extract_intent(
        _definition("shell"),
        "execute_command",
        {"command": "git status --short", "working_dir": str(tmp_path)},
        workspace_root=str(tmp_path),
        mutation=True,
    )
    assert intent.command_base == "git"
    assert intent.command_sub == "status"
    assert intent.working_dir == str(tmp_path)


def test_intent_fails_closed_for_unknown_member(tmp_path: Path) -> None:
    """未知成员没有登记后端，必须不可判定而不是默认放行。"""
    intent = extract_intent(
        {"operations": {"mystery": {"entry": {"path": "operations/mystery.py"}}}},
        "mystery",
        {},
        workspace_root=str(tmp_path),
        mutation=True,
    )
    assert intent.undecidable is True
    assert "no registered backend admission" in intent.reason


def test_intent_fails_closed_for_relative_path_without_workspace() -> None:
    """相对路径缺少解释基准时不可判定。"""
    intent = extract_intent(
        _definition("fs"),
        "write_file",
        {"file_path": "relative.txt"},
        workspace_root=None,
        mutation=True,
    )
    assert intent.undecidable is True


def test_truth_table_allow_deny_and_ceiling(tmp_path: Path) -> None:
    """授予内放行、范围外与包络外拒绝。"""
    facts = _facts(tmp_path)
    policy = PermissionPolicy()
    inside = _write_intent(tmp_path, tmp_path / "inside.txt")
    assert review(facts, policy, inside).decision is PermissionEffect.ALLOW

    outside = _write_intent(tmp_path, tmp_path.parent / "outside.txt")
    assert review(facts, policy, outside).decision is PermissionEffect.DENY
    assert "deployment ceiling" in review(facts, policy, outside).reason

    narrowed = tmp_path / "narrowed"
    facts = PermissionFacts(
        ceiling=(str(tmp_path.resolve()),),
        grant=(str(narrowed.resolve()),),
        effective=intersect_roots((str(narrowed.resolve()),), (str(tmp_path.resolve()),)),
        scope=EffectivePermission(fs_write=True),
        workspace_root=str(tmp_path),
        mutation=True,
    )
    verdict = review(facts, policy, inside)
    assert verdict.decision is PermissionEffect.DENY
    assert "effective granted roots" in verdict.reason


def test_truth_table_explicit_denied_and_missing_capability(tmp_path: Path) -> None:
    """显式拒绝优先于规则；缺少必备能力即使是 full_access 也拒绝。"""
    target = tmp_path / "secret.txt"
    scope = EffectivePermission(fs_write=True, denied_paths=(str(target.resolve()),))
    facts = _facts(tmp_path, scope=scope)
    intent = _write_intent(tmp_path, target)
    policy = PermissionPolicy(
        rules=[
            PermissionRule(
                id="allow-all",
                match={"member": "write_file"},
                effect=PermissionEffect.ALLOW,
            )
        ]
    )
    verdict = review(facts, policy, intent)
    assert verdict.decision is PermissionEffect.DENY
    assert "explicitly denied" in verdict.reason

    denied = _facts(
        tmp_path,
        scope=EffectivePermission(fs_write=False),
        mode=PermissionMode.FULL_ACCESS,
        required=("fs_write",),
    )
    verdict = review(denied, PermissionPolicy(), intent)
    assert verdict.decision is PermissionEffect.DENY
    assert "required capability" in verdict.reason


def test_read_only_denies_mutation_even_with_rule_or_approval(tmp_path: Path) -> None:
    """read_only 用 DENY；规则放行与人工批准都不能覆盖。"""
    facts = _facts(tmp_path, mode=PermissionMode.READ_ONLY)
    policy = PermissionPolicy(
        rules=[
            PermissionRule(
                id="allow-write",
                match={"member": "write_file"},
                effect=PermissionEffect.ALLOW,
            )
        ]
    )
    intent = _write_intent(tmp_path, tmp_path / "a.txt")
    assert review(facts, policy, intent).decision is PermissionEffect.DENY
    assert review(facts, policy, intent, approved=True).decision is PermissionEffect.DENY

    read_intent = extract_intent(
        _definition("fs"),
        "read_file",
        {"file_path": str(tmp_path / "a.txt")},
        workspace_root=str(tmp_path),
        mutation=False,
    )
    assert review(facts, policy, read_intent).decision is PermissionEffect.ALLOW


def test_read_only_keeps_safe_commands_like_standard(tmp_path: Path) -> None:
    """read_only 只拦修改：分析器判 SAFE 的命令与 standard 一致放行。"""
    policy = PermissionPolicy()
    for command in ("ls -la", "git status --short"):
        standard = review(_facts(tmp_path), policy, _command_intent(tmp_path, command))
        read_only = review(
            _facts(tmp_path, mode=PermissionMode.READ_ONLY),
            policy,
            _command_intent(tmp_path, command),
        )
        assert standard.decision is PermissionEffect.ALLOW
        assert read_only.decision is PermissionEffect.ALLOW


def test_read_only_denies_commands_that_would_ask(tmp_path: Path) -> None:
    """需要审批的命令在 read_only 下直接拒绝，不返回 ASK。"""
    verdict = review(
        _facts(tmp_path, mode=PermissionMode.READ_ONLY),
        PermissionPolicy(),
        _command_intent(tmp_path, "git push origin main"),
    )
    assert verdict.decision is PermissionEffect.DENY
    assert "read_only" in verdict.reason


def test_read_only_denies_workspace_write_command(tmp_path: Path) -> None:
    """写重定向在 read_only 下按危险命令拒绝。"""
    verdict = review(
        _facts(tmp_path, mode=PermissionMode.READ_ONLY),
        PermissionPolicy(),
        _command_intent(tmp_path, "echo hi > out.txt"),
    )
    assert verdict.decision is PermissionEffect.DENY


def test_read_only_folds_rule_ask_into_deny(tmp_path: Path) -> None:
    """read_only 不提供审批开口：规则产生的 ASK 折成 DENY。"""
    policy = PermissionPolicy(
        rules=[
            PermissionRule(
                id="ask-read",
                match={"member": "read_file"},
                effect=PermissionEffect.ASK,
            )
        ]
    )
    intent = extract_intent(
        _definition("fs"),
        "read_file",
        {"file_path": str(tmp_path / "a.txt")},
        workspace_root=str(tmp_path),
        mutation=False,
    )
    verdict = review(_facts(tmp_path, mode=PermissionMode.READ_ONLY), policy, intent)
    assert verdict.decision is PermissionEffect.DENY
    assert "read_only" in verdict.reason


def test_safe_shell_composition_and_segment_rules(tmp_path: Path) -> None:
    facts = _facts(tmp_path, scope=EffectivePermission(shell_access=True))
    for command in ("ls | head", "git status && ls"):
        assert review(facts, PermissionPolicy(), _command_intent(tmp_path, command)).decision is (
            PermissionEffect.ALLOW
        )
    policy = PermissionPolicy.model_validate(
        {
            "default": "deny",
            "rules": [{"id": "list-only", "match": {"command_prefix": "ls"}, "effect": "allow"}],
        }
    )
    assert review(facts, policy, _command_intent(tmp_path, "ls")).decision is PermissionEffect.ALLOW
    assert review(facts, policy, _command_intent(tmp_path, "ls | head")).decision is (
        PermissionEffect.DENY
    )
    policy = PermissionPolicy.model_validate(
        {"rules": [{"id": "no-head", "match": {"command_prefix": "head"}, "effect": "deny"}]}
    )
    verdict = review(facts, policy, _command_intent(tmp_path, "ls | head"))
    assert verdict.matched_rule_id == "no-head"


async def test_implicit_standard_respects_project_shell_memory(tmp_path: Path) -> None:
    from ghrah.ability.execution.invocation import OperationCall

    current = PermissionPolicyView(policy=None, revision=0)

    async def load_policy() -> PermissionPolicyView:
        return current

    async def load_shell_allow() -> list[dict[str, str]]:
        return [{"kind": "exact", "key": "pnpm lint"}]

    reviewer = PermissionReviewer(
        definition=_definition("shell"),
        member="execute_command",
        facts=_facts(tmp_path, scope=EffectivePermission(shell_access=True)),
        provider=PermissionPolicyProvider(load_policy),
        enforce=True,
        shell_allow_lookup=load_shell_allow,
    )
    call = OperationCall(arguments={"command": "pnpm lint", "working_dir": str(tmp_path)})
    assert (await reviewer.begin(call)).verdict.decision is PermissionEffect.ALLOW
    current = PermissionPolicyView(policy=PermissionPolicy(), revision=1)
    assert (await reviewer.begin(call)).verdict.decision is PermissionEffect.ASK


def test_full_access_exempts_rules_but_not_hard_invariants(tmp_path: Path) -> None:
    """full_access 跳过规则与默认，但不拆授予、天花板与 DANGEROUS。"""
    facts = _facts(tmp_path, mode=PermissionMode.FULL_ACCESS)
    ask_policy = PermissionPolicy(
        rules=[
            PermissionRule(
                id="ask-write",
                match={"member": "write_file"},
                effect=PermissionEffect.ASK,
            )
        ]
    )
    inside = _write_intent(tmp_path, tmp_path / "a.txt")
    assert review(facts, ask_policy, inside).decision is PermissionEffect.ALLOW

    outside = _write_intent(tmp_path, tmp_path.parent / "outside.txt")
    assert review(facts, ask_policy, outside).decision is PermissionEffect.DENY

    command = extract_intent(
        _definition("shell"),
        "execute_command",
        {"command": "rm -rf /tmp/x"},
        workspace_root=str(tmp_path),
        mutation=True,
    )
    assert review(facts, ask_policy, command).decision is PermissionEffect.DENY


def test_rules_first_match_and_overrides_exemptable_ask(tmp_path: Path) -> None:
    """规则按顺序首条命中；allow 可消解可豁免审批，deny 直接拒绝。"""
    scope = EffectivePermission(
        fs_write=True,
        require_hitl=True,
        allowed_paths=(str((tmp_path / "src").resolve()),),
    )
    facts = _facts(tmp_path, scope=scope)
    intent = _write_intent(tmp_path, tmp_path / "outside-scope.txt")
    assert review(facts, PermissionPolicy(), intent).decision is PermissionEffect.ASK

    allow = PermissionPolicy(
        rules=[
            PermissionRule(
                id="allow-outside",
                match={"member": "write_file"},
                effect=PermissionEffect.ALLOW,
            )
        ]
    )
    assert review(facts, allow, intent).decision is PermissionEffect.ALLOW

    deny_first = PermissionPolicy(
        rules=[
            PermissionRule(
                id="deny-first",
                match={"member": "write_file"},
                effect=PermissionEffect.DENY,
            ),
            PermissionRule(
                id="allow-after",
                match={"member": "write_file"},
                effect=PermissionEffect.ALLOW,
            ),
        ]
    )
    assert review(facts, deny_first, intent).decision is PermissionEffect.DENY

    ask = PermissionPolicy(
        rules=[
            PermissionRule(
                id="ask-write",
                match={"member": "write_file"},
                effect=PermissionEffect.ASK,
            )
        ]
    )
    auto = _facts(tmp_path, scope=scope, auto_approved=True)
    assert review(auto, ask, intent).decision is PermissionEffect.ASK
    assert review(auto, ask, intent, approved=True).decision is PermissionEffect.ALLOW


def test_default_deny_requires_rule(tmp_path: Path) -> None:
    """default=deny 时无规则命中一律拒绝，规则可显式放行。"""
    facts = _facts(tmp_path)
    intent = _write_intent(tmp_path, tmp_path / "a.txt")
    deny = PermissionPolicy(default="deny")
    assert review(facts, deny, intent).decision is PermissionEffect.DENY

    allow = PermissionPolicy(
        default="deny",
        rules=[
            PermissionRule(
                id="allow-write",
                match={"member": "write_file", "path_prefix": "a.txt"},
                effect=PermissionEffect.ALLOW,
            )
        ],
    )
    verdict = review(facts, allow, intent)
    assert verdict.decision is PermissionEffect.ALLOW
    assert verdict.matched_rule_id == "allow-write"


def test_command_fallback_ask_and_dangerous_hard_deny(tmp_path: Path) -> None:
    """命令分类要求审批时 ASK，危险命令即使规则放行也拒绝。"""
    facts = _facts(tmp_path, scope=EffectivePermission(shell_access=True))
    policy = PermissionPolicy()
    push = extract_intent(
        _definition("shell"),
        "execute_command",
        {"command": "git push"},
        workspace_root=str(tmp_path),
        mutation=True,
    )
    assert review(facts, policy, push).decision is PermissionEffect.ASK
    assert review(facts, policy, push, approved=True).decision is PermissionEffect.ALLOW

    allow_all = PermissionPolicy(
        rules=[
            PermissionRule(
                id="allow-command",
                match={"member": "execute_command"},
                effect=PermissionEffect.ALLOW,
            )
        ]
    )
    dangerous = extract_intent(
        _definition("shell"),
        "execute_command",
        {"command": "rm -rf /tmp/x"},
        workspace_root=str(tmp_path),
        mutation=True,
    )
    verdict = review(facts, allow_all, dangerous)
    assert verdict.decision is PermissionEffect.DENY
    assert "dangerous" in verdict.reason


def test_provider_reuses_snapshot_until_revision_changes() -> None:
    """修订不变复用同一快照；修订变化重建。"""
    views = [
        PermissionPolicyView(policy=PermissionPolicy(), revision=1),
        PermissionPolicyView(policy=PermissionPolicy(), revision=1),
        PermissionPolicyView(policy=PermissionPolicy(mode=PermissionMode.READ_ONLY), revision=2),
    ]

    async def loader() -> PermissionPolicyView:
        return views.pop(0)

    provider = PermissionPolicyProvider(loader)

    async def scenario() -> None:
        first = await provider.pin()
        second = await provider.pin()
        assert first is second
        assert first.explicit is True
        third = await provider.pin()
        assert third is not second
        assert third.policy.mode is PermissionMode.READ_ONLY

    import asyncio

    asyncio.run(scenario())


def test_provider_defaults_to_standard_without_saved_policy() -> None:
    """没有策略行时按 standard，并标记为非显式以启用兼容 flags。"""

    async def loader() -> PermissionPolicyView:
        return PermissionPolicyView(policy=None, revision=0)

    async def scenario() -> None:
        provider = PermissionPolicyProvider(loader)
        snapshot = await provider.pin()
        assert snapshot.policy.mode is PermissionMode.NORMAL
        assert snapshot.policy.default == "declaration"
        assert snapshot.explicit is False

    import asyncio

    asyncio.run(scenario())


def test_compat_flags_only_apply_without_saved_policy(tmp_path: Path) -> None:
    """缺省与重置消费旧部署 flags；显式保存 standard 不再消费。"""
    facts = _facts(tmp_path, scope=EffectivePermission(shell_access=True), auto_approved=True)
    push = extract_intent(
        _definition("shell"),
        "execute_command",
        {"command": "git push"},
        workspace_root=str(tmp_path),
        mutation=True,
    )
    policy = PermissionPolicy()
    implicit = review(facts, policy, push, legacy_compat=True)
    assert implicit.decision is PermissionEffect.ALLOW
    explicit = review(facts, policy, push, legacy_compat=False)
    assert explicit.decision is PermissionEffect.ASK

    no_default = _facts(
        tmp_path,
        scope=EffectivePermission(shell_access=True),
        auto_approved=False,
        require_approval_by_default=False,
    )
    assert review(no_default, policy, push, legacy_compat=True).decision is PermissionEffect.DENY


def test_shadow_mapping_tables() -> None:
    """旧 Hook、访问状态与命令分类都折算到同一三态词汇。"""
    from ghrah.ability.execution.hooks import HookResult
    from ghrah.ability.permissions.authority.shadow import (
        effect_of_access_status,
        effect_of_command_category,
        effect_of_hook_result,
    )
    from ghrah.ability.permissions.command_safety import CommandSafetyCategory

    assert effect_of_hook_result(None) is PermissionEffect.ALLOW
    assert effect_of_hook_result(HookResult.continue_()) is PermissionEffect.ALLOW
    assert effect_of_hook_result(HookResult.stop(message="no")) is PermissionEffect.DENY
    assert effect_of_hook_result(HookResult.hitl(message="ask")) is PermissionEffect.ASK
    assert effect_of_access_status(False, "denied") is PermissionEffect.DENY
    assert effect_of_access_status(True, "pending") is PermissionEffect.ASK
    assert effect_of_access_status(True, None) is PermissionEffect.ALLOW
    assert effect_of_command_category(CommandSafetyCategory.SAFE) is PermissionEffect.ALLOW
    assert effect_of_command_category(CommandSafetyCategory.REQUIRE_HITL) is PermissionEffect.ASK
    assert effect_of_command_category(CommandSafetyCategory.DANGEROUS) is PermissionEffect.DENY


def test_provider_reset_keeps_revision_and_compat() -> None:
    """重置保留修订记账，仍按未配置策略参与兼容求值。"""

    async def loader() -> PermissionPolicyView:
        return PermissionPolicyView(policy=None, revision=4)

    async def scenario() -> None:
        snapshot = await PermissionPolicyProvider(loader).pin()
        assert snapshot.revision == 4
        assert snapshot.explicit is False
        assert snapshot.policy.default == "declaration"

    import asyncio

    asyncio.run(scenario())


def test_decision_pins_revision_and_next_call_reads_new(tmp_path: Path) -> None:
    """首审钉住修订；策略变更只影响下一次调用。"""
    from types import SimpleNamespace

    views = [
        PermissionPolicyView(policy=PermissionPolicy(), revision=1),
        PermissionPolicyView(policy=PermissionPolicy(mode=PermissionMode.READ_ONLY), revision=2),
    ]

    async def loader() -> PermissionPolicyView:
        return views.pop(0)

    async def scenario() -> None:
        reviewer = PermissionReviewer(
            definition=_definition("fs"),
            member="write_file",
            facts=_facts(tmp_path),
            provider=PermissionPolicyProvider(loader),
            enforce=True,
        )
        call = SimpleNamespace(arguments={"file_path": str(tmp_path / "a.txt")})
        first = await reviewer.begin(call)
        assert first.verdict.decision is PermissionEffect.ALLOW
        assert first.verdict.policy_revision == 1

        second = await reviewer.begin(call)
        assert second.verdict.decision is PermissionEffect.DENY
        assert second.verdict.policy_revision == 2

        pinned = reviewer.re_review(first, approved=True)
        assert pinned.verdict.policy_revision == 1
        assert pinned.verdict.decision is PermissionEffect.ALLOW

    import asyncio

    asyncio.run(scenario())


def test_arguments_digest_is_order_independent() -> None:
    """参数摘要只取决于内容，与插入顺序无关。"""
    left = arguments_digest({"a": 1, "b": [1, 2]})
    right = arguments_digest({"b": [1, 2], "a": 1})
    assert left == right
    assert left != arguments_digest({"a": 2, "b": [1, 2]})
