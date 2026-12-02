# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""``permissions.explain``：用工具绑定解析成员并做只读试算。"""

from __future__ import annotations

from pathlib import Path

import pytest
from ghrah.protocol.permission_control import (
    PermissionEffect,
    PermissionExplainRequest,
    PermissionMode,
    PermissionPolicy,
    PermissionRule,
)

from ghrah.ability.access import (
    AbilityAccessStore,
    AccessIdentity,
    GrantPolicy,
    StartupGrantMaterializer,
)
from ghrah.ability.assembly import AbilityAssembly
from ghrah.core.agents import AgentInstanceStore
from ghrah.core.unit import CoreUnitConfig
from ghrah.core.wiring import build_core_port
from ghrah.manifest.parser import parse_agent_manifest

AGENT_ID = "a" * 32
AGENT_YAML = """\
manifest: agent
version: "2"
metadata:
  namespace: w1
  name: explainer
  description: permission explain
model:
  endpoint_name: default
system_prompt: Use the selected tools.
max_iterations: 5
abilities:
  - type: conversation
  - ref: ghrah.fs.read_file
  - ref: ghrah.fs.write_file
"""

OPERATOR = AccessIdentity("project", "deployment", None, operator=True)


async def _materialized(
    tmp_path: Path, policy: PermissionPolicy | None = None
) -> tuple[Path, Path]:
    """把 Agent 物化进关系库，可选地保存一份策略，再关闭写连接。"""
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    db_path = tmp_path / "abilities.sqlite3"
    store = await AbilityAccessStore.open(
        db_path,
        "project",
        operators=frozenset({"deployment"}),
        runs=lambda agent: f"{agent}-run",
    )
    try:
        manifest = parse_agent_manifest(AGENT_YAML)
        assembly = AbilityAssembly.select("builtin")
        resolved = assembly.source.resolver().resolve(manifest)
        materializer = StartupGrantMaterializer(
            store=store,
            source=assembly.source,
            actor=OPERATOR,
            policy=GrantPolicy(),
            workspace_root=str(workspace),
        )
        materialized = await materializer.materialize(agent=AGENT_ID, resolved=resolved)
        await materializer.bind_run(AGENT_ID, materialized)
        if policy is not None:
            await store.write_permission_policy(OPERATOR, AGENT_ID, policy, 0)
    finally:
        await store.close()
    return db_path, workspace


def _port(tmp_path: Path, db_path: Path, workspace: Path, **deployment):
    """构造不启动 Core 单元的作用域端口。"""

    def unexpected_core_start(_):
        pytest.fail("permissions.explain should not start Core")

    return build_core_port(
        scope_id="project",
        db_path=str(tmp_path / "action-chains.sqlite3"),
        ability_db_path=str(db_path),
        config_factory=lambda: CoreUnitConfig(
            project_id="project",
            workspace_root=str(workspace),
            **deployment,
        ),
        unit_factory=unexpected_core_start,
    )


async def test_explain_standard_allows_inside_workspace(tmp_path: Path) -> None:
    """缺省 standard 下工作区内的写调用按声明放行。"""
    db_path, workspace = await _materialized(tmp_path)
    port = _port(tmp_path, db_path, workspace)
    try:
        view = await port.permissions.explain(
            agent_id=AGENT_ID,
            request=PermissionExplainRequest(
                tool_name="write_file",
                arguments={"file_path": str(workspace / "note.txt")},
            ),
        )
        assert view.decision is PermissionEffect.ALLOW
        assert view.policy_revision == 0
        assert "auto-approved" in view.reason
    finally:
        await port.aclose()


async def test_explain_applies_the_saved_member_request(tmp_path: Path) -> None:
    db_path, workspace = await _materialized(tmp_path)
    path = tmp_path / "agents.sqlite3"
    instances = AgentInstanceStore(path)
    await instances.start()
    try:
        await instances.save(
            agent_id=AGENT_ID,
            name="explainer",
            config={},
            members=[{"member": "ghrah.fs.write_file", "permissions": {"fs_read_only": True}}],
        )
    finally:
        await instances.close()

    port = _port(tmp_path, db_path, workspace, agent_instances_path=str(path))
    try:
        view = await port.permissions.explain(
            agent_id=AGENT_ID,
            request=PermissionExplainRequest(
                tool_name="write_file",
                arguments={"file_path": str(workspace / "note.txt")},
            ),
        )
        assert view.decision is PermissionEffect.DENY and "fs_write" in view.reason
    finally:
        await port.aclose()


async def test_explain_read_only_denies_mutation(tmp_path: Path) -> None:
    """read_only 策略下写调用试算为 DENY。"""
    db_path, workspace = await _materialized(
        tmp_path, PermissionPolicy(mode=PermissionMode.READ_ONLY)
    )
    port = _port(tmp_path, db_path, workspace)
    try:
        write = await port.permissions.explain(
            agent_id=AGENT_ID,
            request=PermissionExplainRequest(
                tool_name="write_file",
                arguments={"file_path": str(workspace / "note.txt")},
            ),
        )
        assert write.decision is PermissionEffect.DENY
        assert "read_only" in write.reason
        read = await port.permissions.explain(
            agent_id=AGENT_ID,
            request=PermissionExplainRequest(
                tool_name="read_file",
                arguments={"file_path": str(workspace / "note.txt")},
            ),
        )
        assert read.decision is PermissionEffect.ALLOW
    finally:
        await port.aclose()


async def test_explain_returns_matched_rule(tmp_path: Path) -> None:
    """命中规则时返回规则 ID 与三态。"""
    policy = PermissionPolicy(
        rules=[
            PermissionRule(
                id="ask-writes",
                match={"member": "write_file"},
                effect=PermissionEffect.ASK,
            )
        ]
    )
    db_path, workspace = await _materialized(tmp_path, policy)
    port = _port(tmp_path, db_path, workspace)
    try:
        view = await port.permissions.explain(
            agent_id=AGENT_ID,
            request=PermissionExplainRequest(
                tool_name="write_file",
                arguments={"file_path": str(workspace / "note.txt")},
            ),
        )
        assert view.decision is PermissionEffect.ASK
        assert view.matched_rule_id == "ask-writes"
        assert view.policy_revision == 1
    finally:
        await port.aclose()


async def test_explain_unknown_tool_fails_closed(tmp_path: Path) -> None:
    """未知工具绑定按 DENY 返回，不抛异常也不放行。"""
    db_path, workspace = await _materialized(tmp_path)
    port = _port(tmp_path, db_path, workspace)
    try:
        view = await port.permissions.explain(
            agent_id=AGENT_ID,
            request=PermissionExplainRequest(tool_name="not_a_tool", arguments={}),
        )
        assert view.decision is PermissionEffect.DENY
        assert "unknown tool binding" in view.reason
    finally:
        await port.aclose()


async def test_explain_is_read_only(tmp_path: Path) -> None:
    """试算前后策略修订与配置修订不变。"""
    db_path, workspace = await _materialized(
        tmp_path, PermissionPolicy(mode=PermissionMode.READ_ONLY)
    )
    port = _port(tmp_path, db_path, workspace)
    try:
        before = await port.abilities.admin(agent_id=AGENT_ID)
        first = await port.permissions.explain(
            agent_id=AGENT_ID,
            request=PermissionExplainRequest(
                tool_name="write_file",
                arguments={"file_path": str(workspace / "note.txt")},
            ),
        )
        second = await port.permissions.explain(
            agent_id=AGENT_ID,
            request=PermissionExplainRequest(
                tool_name="write_file",
                arguments={"file_path": str(workspace / "note.txt")},
            ),
        )
        after = await port.abilities.admin(agent_id=AGENT_ID)
        assert first == second
        assert before.revision == after.revision
        assert before.lifecycle.state == after.lifecycle.state
    finally:
        await port.aclose()
