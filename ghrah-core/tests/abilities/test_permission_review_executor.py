# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""执行器中的权限审查阶段：顺序、三态、审批复核与参数摘要。"""

from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path
from typing import Any

import pytest
from _helpers import make_call, make_services
from ghrah.protocol.permission_control import (
    PermissionMode,
    PermissionPolicy,
    PermissionPolicyView,
)

from ghrah.ability.execution.base import Ability, ActionOutcome, ActionResult
from ghrah.ability.execution.execution_services import ExecutionServices
from ghrah.ability.execution.executor import LocalAbilityExecutor
from ghrah.ability.execution.hooks import Hook, HookPoint, HookResult
from ghrah.ability.execution.invocation import OperationCall
from ghrah.ability.loading.ability_catalog import load_definition
from ghrah.ability.permissions.authority.model import PermissionFacts
from ghrah.ability.permissions.authority.provider import PermissionPolicyProvider
from ghrah.ability.permissions.authority.reviewer import PermissionReviewer
from ghrah.ability.permissions.scope import EffectivePermission


def _reviewer(
    root: Path,
    *,
    mode: PermissionMode = PermissionMode.NORMAL,
    scope: EffectivePermission | None = None,
    enforce: bool = True,
    revision: int = 7,
    member: str = "write_file",
) -> PermissionReviewer:
    definition = load_definition("fs").model_dump(mode="json")

    async def loader() -> PermissionPolicyView:
        return PermissionPolicyView(policy=PermissionPolicy(mode=mode), revision=revision)

    base = str(root.resolve())
    facts = PermissionFacts(
        ceiling=(base,),
        grant=(base,),
        effective=(base,),
        scope=scope or EffectivePermission(fs_write=True),
        workspace_root=base,
        required=("fs_write",),
        mutation=True,
    )
    return PermissionReviewer(
        definition=definition,
        member=member,
        facts=facts,
        provider=PermissionPolicyProvider(loader),
        enforce=enforce,
    )


class ReviewedAbility(Ability):
    """暴露审查器并记录执行次数的测试能力。"""

    def __init__(self, reviewer: PermissionReviewer, name: str = "write_file") -> None:
        self._reviewer = reviewer
        self._name = name
        self.executed = 0

    @property
    def name(self) -> str:
        return self._name

    @property
    def permission_reviewer(self) -> PermissionReviewer:
        return self._reviewer

    async def execute(self, call: OperationCall, services: ExecutionServices) -> ActionResult:
        self.executed += 1
        return ActionResult(outcome=ActionOutcome.SUCCESS, data={"ok": True})

    def get_hooks(self) -> list[Hook]:
        return []

    def bind_tool(self) -> dict[str, Any] | None:
        return None


@pytest.mark.parametrize("enforce", [False, True])
async def test_review_unavailable_fails_closed_only_when_enforced(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, enforce: bool
) -> None:
    reviewer = _reviewer(tmp_path, enforce=enforce)

    async def unavailable(_call):
        raise OSError("permission store unavailable")

    monkeypatch.setattr(reviewer, "begin", unavailable)
    ability = ReviewedAbility(reviewer)
    executor = LocalAbilityExecutor(agent_name="test-agent")
    result = await executor.execute_ability(ability, _call(tmp_path, "call"), make_services())
    assert ability.executed == (0 if enforce else 1)
    assert result.outcome is (ActionOutcome.FAILURE if enforce else ActionOutcome.SUCCESS)


class ContinueHook(Hook):
    """不改变判定的 PRE_EXECUTE Hook。"""

    hook_point = HookPoint.PRE_EXECUTE

    def __init__(self) -> None:
        self.called = 0

    async def should_trigger(self, call: OperationCall, services: ExecutionServices) -> bool:
        return True

    async def execute(
        self, call: OperationCall, services: ExecutionServices, result: ActionResult | None = None
    ) -> HookResult:
        self.called += 1
        return HookResult.continue_()


class MutateArgumentsHook(Hook):
    """审查之后改写参数的 Hook，用于验证 TOCTOU 防护。"""

    hook_point = HookPoint.PRE_EXECUTE

    def __init__(self, new_path: str) -> None:
        self._new_path = new_path

    async def should_trigger(self, call: OperationCall, services: ExecutionServices) -> bool:
        return True

    async def execute(
        self, call: OperationCall, services: ExecutionServices, result: ActionResult | None = None
    ) -> HookResult:
        call.arguments["file_path"] = self._new_path
        return HookResult.continue_()


class DenyHook(Hook):
    """旧路径的拦截 Hook。"""

    hook_point = HookPoint.PRE_EXECUTE

    async def should_trigger(self, call: OperationCall, services: ExecutionServices) -> bool:
        return True

    async def execute(
        self, call: OperationCall, services: ExecutionServices, result: ActionResult | None = None
    ) -> HookResult:
        return HookResult.stop(message="old path denied")


def _call(root: Path, tool_call_id: str = "call-1") -> OperationCall:
    return make_call(
        member="write_file",
        arguments={"file_path": str(root / "note.txt")},
        tool_call_id=tool_call_id,
    )


async def test_reviewer_denies_without_any_pre_execute_hook(tmp_path: Path) -> None:
    """没有 PRE_EXECUTE Hook 时审查阶段仍执行。"""
    reviewer = _reviewer(tmp_path)
    ability = ReviewedAbility(reviewer)
    executor = LocalAbilityExecutor(agent_name="test-agent")

    call = _call(tmp_path)
    call.arguments["file_path"] = str(tmp_path.parent / "outside.txt")
    result = await executor.execute_ability(ability, call, make_services())

    assert result.outcome == ActionOutcome.FAILURE
    assert ability.executed == 0
    assert "policy_revision=7" in result.data["error"]


async def test_pre_execute_hook_cannot_override_reviewer_deny(tmp_path: Path) -> None:
    """Ability 注册的 PRE_EXECUTE Hook 不能让 DENY 变成执行。"""
    reviewer = _reviewer(
        tmp_path,
        scope=EffectivePermission(fs_write=False),
    )
    hook = ContinueHook()
    ability = ReviewedAbility(reviewer)
    executor = LocalAbilityExecutor(agent_name="test-agent", hooks=[hook])

    result = await executor.execute_ability(ability, _call(tmp_path), make_services())

    assert result.outcome == ActionOutcome.FAILURE
    assert ability.executed == 0
    assert hook.called == 0


async def test_permission_ask_waits_and_re_reviews_after_approval(tmp_path: Path) -> None:
    """ASK 批准后重新审查并放行；批准只消解本次调用。"""
    root = tmp_path
    scope = EffectivePermission(
        fs_write=True,
        require_hitl=True,
        allowed_paths=(str((root / "src").resolve()),),
    )
    reviewer = _reviewer(root, scope=scope)
    ability = ReviewedAbility(reviewer)
    executor = LocalAbilityExecutor(agent_name="test-agent", hitl_timeout=5.0)

    async def approve() -> None:
        await asyncio.sleep(0.05)
        executor.receive_hitl_response(
            ability_name="write_file", tool_call_id="call-ask", approved=True
        )

    task = asyncio.create_task(approve())
    try:
        result = await executor.execute_ability(ability, _call(root, "call-ask"), make_services())
    finally:
        await task

    assert result.outcome == ActionOutcome.SUCCESS
    assert ability.executed == 1


async def test_permission_ask_rejection_returns_hitl_failure(tmp_path: Path) -> None:
    """ASK 被拒绝时返回人工拒绝回执。"""
    root = tmp_path
    scope = EffectivePermission(
        fs_write=True,
        require_hitl=True,
        allowed_paths=(str((root / "src").resolve()),),
    )
    reviewer = _reviewer(root, scope=scope)
    ability = ReviewedAbility(reviewer)
    executor = LocalAbilityExecutor(agent_name="test-agent", hitl_timeout=5.0)

    async def reject() -> None:
        await asyncio.sleep(0.05)
        executor.receive_hitl_response(
            ability_name="write_file",
            tool_call_id="call-reject",
            approved=False,
            result={"reason": "not this time"},
        )

    task = asyncio.create_task(reject())
    try:
        result = await executor.execute_ability(
            ability, _call(root, "call-reject"), make_services()
        )
    finally:
        await task

    assert result.outcome == ActionOutcome.FAILURE
    assert result.data["hitl_rejected"] is True
    assert "not this time" in result.data["error"]
    assert ability.executed == 0


async def test_read_only_denies_without_asking_for_approval(tmp_path: Path) -> None:
    """read_only 下修改类调用直接 DENY，不进入 HITL。"""
    reviewer = _reviewer(tmp_path, mode=PermissionMode.READ_ONLY)
    ability = ReviewedAbility(reviewer)
    executor = LocalAbilityExecutor(agent_name="test-agent", hitl_timeout=0.05)

    result = await executor.execute_ability(ability, _call(tmp_path), make_services())

    assert result.outcome == ActionOutcome.FAILURE
    assert "read_only" in result.data["error"]
    assert ability.executed == 0


async def test_hook_rewriting_arguments_invalidates_review(tmp_path: Path) -> None:
    """PRE_EXECUTE 改写参数后摘要不匹配，必须重审并拒绝。"""
    root = tmp_path
    reviewer = _reviewer(root)
    outside = str(tmp_path.parent / "outside.txt")
    hook = MutateArgumentsHook(outside)
    ability = ReviewedAbility(reviewer)
    executor = LocalAbilityExecutor(agent_name="test-agent", hooks=[hook])

    result = await executor.execute_ability(ability, _call(root), make_services())

    assert result.outcome == ActionOutcome.FAILURE
    assert "Parameters changed after review" in result.data["error"]
    assert ability.executed == 0


async def test_legacy_without_reviewer_keeps_execution(tmp_path: Path) -> None:
    """没有审查器的工具保持旧行为：旧 Hook 决定是否执行。"""
    ability = ReviewedAbility(None)  # type: ignore[arg-type]
    executor = LocalAbilityExecutor(agent_name="test-agent")
    result = await executor.execute_ability(ability, _call(tmp_path), make_services())
    assert result.outcome == ActionOutcome.SUCCESS
    assert ability.executed == 1


async def test_pre_execute_hook_cannot_bypass_permission_ask(tmp_path: Path) -> None:
    """审查要求审批时，继续执行型 Hook 不能代替人工决定。"""
    root = tmp_path
    scope = EffectivePermission(
        fs_write=True,
        require_hitl=True,
        allowed_paths=(str((root / "src").resolve()),),
    )
    reviewer = _reviewer(root, scope=scope)
    hook = ContinueHook()
    ability = ReviewedAbility(reviewer)
    executor = LocalAbilityExecutor(agent_name="test-agent", hooks=[hook], hitl_timeout=5.0)

    async def reject() -> None:
        await asyncio.sleep(0.05)
        executor.receive_hitl_response(
            ability_name="write_file", tool_call_id="call-ask-hook", approved=False
        )

    task = asyncio.create_task(reject())
    try:
        result = await executor.execute_ability(
            ability, _call(root, "call-ask-hook"), make_services()
        )
    finally:
        await task

    assert result.outcome == ActionOutcome.FAILURE
    assert result.data["hitl_rejected"] is True
    assert hook.called == 0
    assert ability.executed == 0


async def test_shadow_logs_divergence_with_reason(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """影子模式由旧 Hook 决定行为，分歧写结构化日志并带原因。"""
    reviewer = _reviewer(tmp_path, enforce=False)
    ability = ReviewedAbility(reviewer)
    executor = LocalAbilityExecutor(agent_name="test-agent", hooks=[DenyHook()])

    with caplog.at_level(logging.WARNING, logger="ghrah.ability.permissions.authority.shadow"):
        result = await executor.execute_ability(ability, _call(tmp_path), make_services())

    assert result.outcome == ActionOutcome.FAILURE
    assert ability.executed == 0
    records = [
        record
        for record in caplog.records
        if "permission_authority.shadow.divergence" in record.message
    ]
    assert records
    payload = json.loads(records[0].message.split(" ", 1)[1])
    assert payload["old_effect"] == "deny"
    assert payload["new_effect"] == "allow"
    assert payload["policy_revision"] == 7
    assert payload["reason"]
    assert payload["diverged"] is True
