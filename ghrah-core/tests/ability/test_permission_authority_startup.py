# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""部署开关决定投影工具的审查器与旧权限 Hook 的挂载。"""

from __future__ import annotations

from pathlib import Path

import pytest
from ghrah.protocol.ability_tree import RevokeAbilityRequest
from ghrah.protocol.permission_control import PermissionMode, PermissionPolicy

from ghrah.ability.access import (
    AbilityAccessStore,
    AccessIdentity,
    GrantPolicy,
    StartupGrantMaterializer,
)
from ghrah.ability.assembly import AbilityAssembly
from ghrah.ability.execution.execution_services import ExecutionServices
from ghrah.ability.execution.executor import HITLWaitResult, LocalAbilityExecutor
from ghrah.ability.execution.invocation import OperationCall
from ghrah.ability.permissions.command_safety import CommandApprovalHook
from ghrah.ability.permissions.fs_permissions import AccessApprovalHook
from ghrah.manifest.parser import parse_agent_manifest
from ghrah.manifest.types import PermissionFlags

AGENT_ID = "a" * 32
AGENT_YAML = """\
manifest: agent
version: "2"
metadata:
  namespace: w1
  name: authority
  description: permission authority switch
model:
  endpoint_name: default
system_prompt: Use the selected tools.
max_iterations: 5
abilities:
  - type: conversation
  - ref: ghrah.fs.read_file
  - ref: ghrah.fs.write_file
  - ref: ghrah.shell.execute_command
"""

OPERATOR = AccessIdentity("project", "deployment", None, operator=True)


def _materializer(store, assembly, tmp_path: Path, authority: str) -> StartupGrantMaterializer:
    return StartupGrantMaterializer(
        store=store,
        source=assembly.source,
        actor=OPERATOR,
        policy=GrantPolicy(),
        workspace_root=str(tmp_path),
        permission_authority=authority,
    )


@pytest.fixture
async def store(tmp_path: Path):
    """打开项目关系库。"""
    db = await AbilityAccessStore.open(
        tmp_path / "project.db",
        "project",
        operators=frozenset({"deployment"}),
        runs=lambda agent: f"{agent}-run",
    )
    try:
        yield db
    finally:
        await db.close()


def _resolved():
    manifest = parse_agent_manifest(AGENT_YAML)
    assembly = AbilityAssembly.select("builtin")
    return assembly, assembly.source.resolver().resolve(manifest)


def _tools(result):
    return {item.member: item for item in result.tools}


async def test_legacy_keeps_permission_hooks_without_reviewer(store, tmp_path: Path) -> None:
    """legacy 挂旧权限 Hook，不构造审查器。"""
    assembly, resolved = _resolved()
    result = await _materializer(store, assembly, tmp_path, "legacy").materialize(
        agent=AGENT_ID, resolved=resolved
    )
    write_file = next(item for item in result.abilities if item.name == "write_file")
    command = next(item for item in result.abilities if item.name == "execute_command")
    assert write_file.permission_reviewer is None
    assert command.permission_reviewer is None
    write_hooks = [hook.inner for hook in write_file.get_hooks()]
    command_hooks = [hook.inner for hook in command.get_hooks()]
    assert any(isinstance(hook, AccessApprovalHook) for hook in write_hooks)
    assert any(isinstance(hook, CommandApprovalHook) for hook in command_hooks)


async def test_shadow_keeps_hooks_and_adds_observer(store, tmp_path: Path) -> None:
    """shadow 保留旧 Hook 决定行为，同时构造不执行的审查器。"""
    assembly, resolved = _resolved()
    result = await _materializer(store, assembly, tmp_path, "shadow").materialize(
        agent=AGENT_ID, resolved=resolved
    )
    write_file = next(item for item in result.abilities if item.name == "write_file")
    assert write_file.permission_reviewer is not None
    assert write_file.permission_reviewer.enforce is False
    assert any(isinstance(hook.inner, AccessApprovalHook) for hook in write_file.get_hooks())


async def test_v2_removes_permission_hooks_and_enforces_reviewer(store, tmp_path: Path) -> None:
    """v2 由审查器决定，旧权限 Hook 不再挂载。"""
    assembly, resolved = _resolved()
    result = await _materializer(store, assembly, tmp_path, "v2").materialize(
        agent=AGENT_ID, resolved=resolved
    )
    write_file = next(item for item in result.abilities if item.name == "write_file")
    command = next(item for item in result.abilities if item.name == "execute_command")
    assert write_file.permission_reviewer is not None
    assert write_file.permission_reviewer.enforce is True
    assert command.permission_reviewer is not None
    assert not any(isinstance(hook.inner, AccessApprovalHook) for hook in write_file.get_hooks())
    assert not any(isinstance(hook.inner, CommandApprovalHook) for hook in command.get_hooks())
    assert all(tool.name != "run_script" for tool in result.abilities)
    script = await result.abilities.tool_surface.run_script(OperationCall())
    assert "unavailable under permission authority v2" in script.data["error"]


async def test_v2_projects_facts_from_current_authorities(store, tmp_path: Path) -> None:
    """facts 如实反映部署包络、授予根与交集。"""
    assembly, resolved = _resolved()
    result = await _materializer(store, assembly, tmp_path, "v2").materialize(
        agent=AGENT_ID, resolved=resolved
    )
    write_file = next(item for item in result.abilities if item.name == "write_file")
    facts = write_file.permission_reviewer._facts
    root = str(tmp_path.resolve())
    assert facts.ceiling == (root,)
    assert facts.grant == (root,)
    assert facts.effective == (root,)
    assert facts.mutation is True
    assert facts.required == ("fs_write",)


def test_config_defaults_to_legacy() -> None:
    """部署开关默认 legacy，生产行为不变。"""
    from ghrah.core.unit import CoreUnitConfig

    assert CoreUnitConfig().permission_authority == "legacy"


async def test_grant_revocation_during_approval_stops_real_projected_tool(
    store, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assembly, resolved = _resolved()
    materializer = _materializer(store, assembly, tmp_path, "v2")
    built = await materializer.materialize(agent=AGENT_ID, resolved=resolved)
    await materializer.bind_run(AGENT_ID, built)
    tool = next(tool for tool in built.abilities if tool.name == "read_file")
    binding = _tools(built)["read_file"]
    await store.write_permission_policy(
        OPERATOR,
        AGENT_ID,
        PermissionPolicy.model_validate(
            {"rules": [{"id": "ask-read", "match": {"member": "read_file"}, "effect": "ask"}]}
        ),
        0,
    )
    note = tmp_path / "note.txt"
    note.write_text("must not be returned", encoding="utf-8")
    executor = LocalAbilityExecutor(agent_name="test")
    approval_requested = False

    async def approve_after_revocation(*_args, **_kwargs):
        nonlocal approval_requested
        approval_requested = True
        await store.write_revoke(
            OPERATOR,
            AGENT_ID,
            RevokeAbilityRequest(
                alias=binding.alias,
                expected_revision=built.revision,
                members=["operations/read_file"],
            ),
        )
        return HITLWaitResult(outcome="approved")

    monkeypatch.setattr(executor, "_await_hitl_request", approve_after_revocation)
    result = await executor.execute_ability(
        tool, OperationCall(arguments={"file_path": str(note)}), ExecutionServices()
    )
    assert approval_requested
    assert result.outcome.value == "failure"
    assert "grant or tool binding was revoked" in result.data["error"]


@pytest.mark.parametrize("version", [None, "0.1.0"])
async def test_full_access_keeps_path_bound_for_restored_tool(
    store, tmp_path: Path, version: str | None
) -> None:
    assembly, resolved = _resolved()
    entry = next(item for item in resolved.abilities if item.ability_name == "ghrah.fs.read_file")
    for ability in resolved.abilities:
        if ability.ability_name.startswith("ghrah.fs."):
            ability.package_version = version
    inside = tmp_path / "allowed"
    inside.mkdir()
    entry.requested_permissions = PermissionFlags(allowed_paths=[str(inside)], require_hitl=False)
    materializer = _materializer(store, assembly, tmp_path, "v2")
    await materializer.materialize(agent=AGENT_ID, resolved=resolved)
    built = await materializer.materialize_stored(agent=AGENT_ID, resolved=resolved)
    await materializer.bind_run(AGENT_ID, built)
    await store.write_permission_policy(
        OPERATOR, AGENT_ID, PermissionPolicy(mode=PermissionMode.FULL_ACCESS), 0
    )
    tool = next(tool for tool in built.abilities if tool.name == "read_file")
    executor = LocalAbilityExecutor(agent_name="test")
    allowed, denied = inside / "note.txt", tmp_path / "note.txt"
    for path in (allowed, denied):
        path.write_text("contents", encoding="utf-8")

    ok = await executor.execute_ability(
        tool, OperationCall(arguments={"file_path": str(allowed)}), ExecutionServices()
    )
    blocked = await executor.execute_ability(
        tool, OperationCall(arguments={"file_path": str(denied)}), ExecutionServices()
    )
    assert ok.outcome.value == "success"
    assert blocked.outcome.value == "failure"
    assert "outside the declared access scope" in blocked.data["error"]


def test_deployment_permission_reports_configured_authority() -> None:
    """配置读面不再硬编码 legacy。"""
    from ghrah.core.read.agent_config import deployment_permission
    from ghrah.core.unit import CoreUnitConfig

    view = deployment_permission(CoreUnitConfig(permission_authority="shadow"))
    assert view.authority_mode == "shadow"
