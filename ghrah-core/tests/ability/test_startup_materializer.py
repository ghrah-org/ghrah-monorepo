# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""启动物化：包实例登记、授权核定、工具选择与定义面 schema 投影。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from _helpers import make_call, make_services
from ghrah.protocol.ability_tree import (
    BindToolRequest,
    GrantAbilityRequest,
    MemberAxes,
    RevokeAbilityRequest,
    UnbindToolRequest,
)

from ghrah.ability.access import (
    AbilityAccessStore,
    AccessIdentity,
    GrantInstance,
    GrantPolicy,
    GrantRule,
    MigrationGrant,
    StartupGrantError,
    StartupGrantMaterializer,
    migrate_agent,
)
from ghrah.ability.assembly import AbilityAssembly
from ghrah.ability.surface.naming import META_TOOL_NAMES
from ghrah.manifest.parser import parse_agent_manifest

AGENT_YAML = """\
manifest: agent
version: "2"
metadata:
  namespace: w1
  name: consumer
  description: W1 startup materialization
model:
  endpoint_name: default
system_prompt: Use the selected tools.
max_iterations: 5
abilities:
  - type: conversation
  - ref: ghrah.fs.read_file
  - ref: ghrah.fs.list_directory
"""

AGENT_CORE_YAML = """\
manifest: agent
version: "2"
metadata:
  namespace: w1
  name: consumer
  description: W1 startup materialization
model:
  endpoint_name: default
system_prompt: Use the selected tools.
max_iterations: 5
abilities:
  - type: conversation
  - ref: ghrah.core.session_info
"""

AGENT_CONTROL_ONLY = """\
manifest: agent
version: "2"
metadata:
  namespace: w1
  name: loop
  description: control only
model:
  endpoint_name: default
system_prompt: loop
max_iterations: 5
abilities:
  - type: conversation
  - type: end_task
"""

DEPLOY = AccessIdentity("project", "deployment", "control", True, "deployment")

AGENT_SCOPED_YAML = """\
manifest: agent
version: "2"
metadata:
  namespace: w1
  name: consumer
  description: W1 scoped permissions
model:
  endpoint_name: default
system_prompt: Use the selected tools.
max_iterations: 5
abilities:
  - type: conversation
  - ref: ghrah.fs.read_file
    permissions:
      allowed_paths:
        - ./src
      require_hitl: true
"""

AGENT_UNSCOPED_HITL_YAML = """\
manifest: agent
version: "2"
metadata:
  namespace: w1
  name: consumer
  description: W1 declared hitl without narrowing
model:
  endpoint_name: default
system_prompt: Use the selected tools.
max_iterations: 5
abilities:
  - type: conversation
  - ref: ghrah.fs.read_file
    permissions:
      require_hitl: true
"""


def _resolved(text: str):
    """解析并解析 Agent 声明；只使用新来源，不接旧注册表。"""
    manifest = parse_agent_manifest(text)
    assembly = AbilityAssembly.select("builtin")
    return assembly, assembly.source.resolver().resolve(manifest)


@pytest.fixture
async def store(tmp_path: Path):
    """打开项目关系库并交给启动物化层。"""
    db = await AbilityAccessStore.open(
        tmp_path / "project.db",
        "project",
        operators=frozenset({"deployment", "migration"}),
        runs=lambda agent: f"{agent}-run",
    )
    try:
        yield db
    finally:
        await db.close()


def _materializer(db, assembly, tmp_path: Path | None, policy=GrantPolicy(), **kwargs):
    """构造启动物化器；默认空策略（用模板结果）与临时工作区。"""

    class RegisteredMaterializer(StartupGrantMaterializer):
        async def materialize(self, **kwargs):
            result = await super().materialize(**kwargs)
            await self.bind_run(kwargs["agent"], result)
            return result

    return RegisteredMaterializer(
        store=db,
        source=assembly.source,
        actor=DEPLOY,
        policy=policy,
        workspace_root=str(tmp_path) if tmp_path is not None else None,
        **kwargs,
    )


def _business_tools(result):
    """普通成员断言与系统元工具分开；系统授予在工具面集成用例独立验证。"""
    return [item for item in result.tools if item.member not in META_TOOL_NAMES]


def _business_abilities(result):
    return [item for item in result.abilities if item.name not in META_TOOL_NAMES | {"run_script"}]


def _without_system(names):
    return tuple(name for name in names if name not in META_TOOL_NAMES)


async def test_template_grants_requested_members_and_projects_tools(store, tmp_path):
    """模板申请的两个成员被授予并选定；工具 schema 来自定义面。"""
    assembly, resolved = _resolved(AGENT_YAML)
    result = await _materializer(store, assembly, tmp_path).materialize(
        agent="aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa", resolved=resolved
    )
    assert [binding.member for binding in _business_tools(result)] == [
        "list_directory",
        "read_file",
    ]
    assert [binding.tool_name for binding in _business_tools(result)] == [
        "list_directory",
        "read_file",
    ]
    assert [item.name for item in _business_abilities(result)] == [
        "conversation",
        "list_directory",
        "read_file",
    ]
    read_file = next(item for item in result.abilities if item.name == "read_file")
    schema = read_file.bind_tool()
    assert schema["function"]["name"] == "read_file"
    assert schema["function"]["parameters"]["properties"]["file_path"]["type"] == "string"

    records = await store.grants(DEPLOY, "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa")
    assert [record.alias for record in records] == ["core", "fs"]
    assert set(next(item for item in records if item.alias == "core").members) == META_TOOL_NAMES
    assert next(item for item in records if item.alias == "fs").members == (
        "list_directory",
        "read_file",
    )
    assert next(item for item in records if item.alias == "fs").source == "deployment"
    assert list(
        _without_system(await store.tool_names(DEPLOY, "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"))
    ) == [
        "list_directory",
        "read_file",
    ]
    assert (await store.list_instances(DEPLOY)) == ["ghrah-core", "ghrah-fs"]


async def test_projected_ability_executes_read_file(store, tmp_path):
    """包装层不改变执行语义：真实读取仍走原执行实例。"""
    assembly, resolved = _resolved(AGENT_YAML)
    target = tmp_path / "note.txt"
    target.write_text("w1 content", encoding="utf-8", newline="\n")
    result = await _materializer(store, assembly, tmp_path).materialize(
        agent="aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa", resolved=resolved
    )
    read_file = next(item for item in result.abilities if item.name == "read_file")
    outcome = await read_file.execute(
        make_call(arguments={"file_path": str(target)}), make_services()
    )
    assert outcome.outcome.value == "success"
    assert outcome.data["content"] == "w1 content"


async def test_filesystem_roots_survive_restore_and_deny_common_parent(store, tmp_path):
    """两个显式文件根可读，公共父目录与符号链接越界仍由接纳层拒绝。"""
    primary = tmp_path / "workspace"
    extra = tmp_path / "repository"
    primary.mkdir()
    extra.mkdir()
    first = primary / "first.txt"
    second = extra / "second.txt"
    outside = tmp_path / "private.txt"
    first.write_text("workspace", newline="\n")
    second.write_text("repository", newline="\n")
    outside.write_text("private", newline="\n")
    roots = (str(primary), str(extra))
    assembly, resolved = _resolved(AGENT_YAML)
    agent = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
    from ghrah.ability.access.migration import MigrationGrant, migrate_agent

    await migrate_agent(
        store,
        agent,
        grants=[MigrationGrant(package="ghrah.fs", members=("read_file", "list_directory"))],
        workspace_root=str(primary),
        filesystem_roots=roots,
    )
    for policy in (None, GrantPolicy(), None):
        materializer = _materializer(
            store, assembly, primary, policy=policy, filesystem_roots=roots
        )
        try:
            result = await materializer.materialize(agent=agent, resolved=resolved)
            read = next(item for item in result.abilities if item.name == "read_file")
            for path, expected in ((first, "workspace"), (second, "repository")):
                outcome = await read.execute(
                    make_call(arguments={"file_path": str(path)}), make_services()
                )
                assert outcome.outcome.value == "success", outcome.data
                assert outcome.data["content"] == expected
            refused = await read.execute(
                make_call(arguments={"file_path": str(outside)}), make_services()
            )
            assert refused.outcome.value == "failure"
            record = next(
                record for record in await store.grants(DEPLOY, agent) if record.alias == "fs"
            )
            assert set(record.roots) == set(roots)
            assert (await store.instance(record.instance_id))["root"] == str(tmp_path)
        finally:
            await materializer.close_agent_resources(agent)
    if hasattr(Path, "symlink_to"):
        link = extra / "escape"
        try:
            link.symlink_to(outside)
        except OSError:
            return
        from ghrah.ability.permissions.fs_permissions import FSPermissionChecker

        checker = FSPermissionChecker(workspace_root=str(primary), sandbox_roots=roots)
        assert checker.check_read_path(str(link))[0] is False


async def test_replace_policy_grants_whole_package(store, tmp_path):
    """replace 模式下策略给出完整集合；整包展开带来模板未申请的工具。"""
    assembly, resolved = _resolved(AGENT_YAML)
    policy = GrantPolicy(mode="replace", rules=(GrantRule(package="ghrah.fs"),))
    result = await _materializer(store, assembly, tmp_path, policy).materialize(
        agent="aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa", resolved=resolved
    )
    names = {item.name for item in result.abilities}
    assert {"read_file", "write_file", "edit_file", "list_directory"} <= names
    assert "conversation" in names
    record = next(
        item
        for item in await store.grants(DEPLOY, "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa")
        if item.alias == "fs"
    )
    assert "write_file" in record.members


async def test_merge_policy_revokes_a_requested_member(store, tmp_path):
    """merge 移除后，目标成员既不在授权里也不在工具表里。"""
    assembly, resolved = _resolved(AGENT_YAML)
    policy = GrantPolicy(
        rules=(GrantRule(package="ghrah.fs", operation="list_directory", effect="revoke"),)
    )
    materializer = _materializer(store, assembly, tmp_path, policy)
    agent = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
    result = await materializer.materialize(agent=agent, resolved=resolved)
    assert [binding.member for binding in _business_tools(result)] == ["read_file"]
    assert [item.name for item in _business_abilities(result)] == ["conversation", "read_file"]
    projector = materializer.tool_table_projector(agent, result)
    assert _without_system(await projector()) == ("read_file",)


@pytest.mark.parametrize(
    ("policy", "requested", "expected"),
    [
        (None, "", ("list_directory", "read_file")),
        (
            GrantPolicy(
                rules=(GrantRule(package="ghrah.fs", operation="list_directory", effect="revoke"),)
            ),
            "  - ref: ghrah.fs.list_directory\n",
            ("read_file",),
        ),
        (
            GrantPolicy(rules=(GrantRule(package="ghrah.fs", effect="revoke"),)),
            "",
            (),
        ),
        (
            GrantPolicy(
                mode="replace",
                rules=(GrantRule(package="ghrah.core", operation="session_info"),),
            ),
            "",
            (),
        ),
    ],
)
async def test_admin_only_package_respects_startup_policy(
    store, tmp_path, policy, requested, expected
):
    _, seed = _resolved(AGENT_YAML)
    assembly, initial_resolved = _resolved(AGENT_CORE_YAML)
    _, resolved = _resolved(AGENT_CORE_YAML + requested)
    initial = _materializer(store, assembly, tmp_path)
    agent = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
    await initial.materialize(agent="bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb", resolved=seed)
    started = await initial.materialize(agent=agent, resolved=initial_resolved)
    root = tmp_path / "narrow"
    root.mkdir()
    admin = AccessIdentity("project", "deployment", "control", True, "admin")
    await store.write_grant(
        admin,
        agent,
        GrantAbilityRequest(
            alias="fs",
            instance_id="ghrah-fs",
            expected_revision=started.revision,
            members=["list_directory", "read_file"],
            allowed_roots=[str(root)],
        ),
    )

    materializer = _materializer(store, assembly, tmp_path, policy)
    first = await materializer.materialize(agent=agent, resolved=resolved)
    second = await materializer.materialize(agent=agent, resolved=resolved)
    assert first.revision == second.revision
    assert tuple(item.member for item in _business_tools(second) if item.alias == "fs") == expected
    assert {item.name for item in second.abilities}.intersection(
        {"list_directory", "read_file"}
    ) == set(expected)
    grants = {record.alias: record for record in await store.grants(DEPLOY, agent)}
    if expected:
        assert grants["fs"].members == expected
        assert grants["fs"].roots == (str(root),)
        assert grants["fs"].source == "admin"
    else:
        assert "fs" not in grants


async def test_materialize_is_idempotent(store, tmp_path):
    """重复启动物化不产生新历史，工具映射保持稳定。"""
    assembly, resolved = _resolved(AGENT_YAML)
    materializer = _materializer(store, assembly, tmp_path)
    first = await materializer.materialize(
        agent="aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa", resolved=resolved
    )
    before = await store.changes(DEPLOY)
    second = await materializer.materialize(
        agent="aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa", resolved=resolved
    )
    assert second.granted == () and second.revoked == ()
    assert second.revision == first.revision
    assert await store.changes(DEPLOY) == before
    assert [binding.tool_name for binding in second.tools] == [
        binding.tool_name for binding in first.tools
    ]


async def test_next_manifest_revokes_stale_package_and_unbinds_tools(store, tmp_path):
    """下一次启动只保留目标包；旧包授权与工具选择被撤销。"""
    assembly, resolved = _resolved(AGENT_YAML)
    materializer = _materializer(store, assembly, tmp_path)
    await materializer.materialize(agent="aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa", resolved=resolved)
    assert _without_system(await store.tool_names(DEPLOY, "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa")) == (
        "list_directory",
        "read_file",
    )

    _, core_resolved = _resolved(AGENT_CORE_YAML)
    result = await materializer.materialize(
        agent="aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa", resolved=core_resolved
    )
    assert result.revoked == ("fs",)
    assert [
        record.alias for record in await store.grants(DEPLOY, "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa")
    ] == ["core"]
    assert _without_system(await store.tool_names(DEPLOY, "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa")) == (
        "session_info",
    )


async def test_control_only_manifest_fails_closed(store, tmp_path):
    """只有循环控制成员时没有可授权的包，直接失败而非静默启动。"""
    assembly, resolved = _resolved(AGENT_CONTROL_ONLY)
    with pytest.raises(StartupGrantError, match="能力包成员"):
        await _materializer(store, assembly, tmp_path).materialize(
            agent="aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa", resolved=resolved
        )


async def test_unknown_policy_package_fails_closed(store, tmp_path):
    """策略引用本次启动未解析的包时失败，不回退模板授予。"""
    assembly, resolved = _resolved(AGENT_YAML)
    policy = GrantPolicy(rules=(GrantRule(package="other.package"),))
    with pytest.raises(StartupGrantError, match="未解析的包"):
        await _materializer(store, assembly, tmp_path, policy).materialize(
            agent="aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa", resolved=resolved
        )


async def test_file_members_without_workspace_fail_closed(store):
    """文件类成员没有明确工作区时不授予，避免拿实例根当授权根。"""
    assembly, resolved = _resolved(AGENT_YAML)
    with pytest.raises(StartupGrantError, match="workspace_root"):
        await _materializer(store, assembly, None).materialize(
            agent="aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa", resolved=resolved
        )


async def test_selected_member_schema_matches_captured_definition(store, tmp_path):
    """工具 schema 与已提交版本定义一致，不从实现脚本二次读取。"""
    assembly, resolved = _resolved(AGENT_YAML)
    result = await _materializer(store, assembly, tmp_path).materialize(
        agent="aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa", resolved=resolved
    )
    version = next(
        item
        for item in await store.list_versions(DEPLOY)
        if "read_file" in item.definition().operations
    )
    definition = json.loads(version.definition_json)
    schema = next(item for item in result.abilities if item.name == "read_file").bind_tool()
    assert schema["function"]["parameters"] == definition["operations"]["read_file"]["input_schema"]


async def test_revoke_after_startup_denies_next_execution(store, tmp_path):
    """撤销立即影响下一次调用：已物化的工具在执行接纳处被拒绝。"""
    assembly, resolved = _resolved(AGENT_YAML)
    target = tmp_path / "note.txt"
    target.write_text("w1 content", encoding="utf-8", newline="\n")
    result = await _materializer(store, assembly, tmp_path).materialize(
        agent="aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa", resolved=resolved
    )
    read_file = next(item for item in result.abilities if item.name == "read_file")
    revision = await store.agent_revision(DEPLOY, "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa")
    await store.revoke(
        DEPLOY,
        "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
        RevokeAbilityRequest(alias="fs", expected_revision=revision),
    )
    outcome = await read_file.execute(
        make_call(arguments={"file_path": str(target)}), make_services()
    )
    assert outcome.outcome.value == "failure"
    assert "Access denied" in outcome.data["error"]


async def test_execution_rejects_path_outside_workspace(store, tmp_path):
    """清单允许但实际路径越界：执行接纳在读取前拒绝，没有文件效果。"""
    assembly, resolved = _resolved(AGENT_YAML)
    outside = tmp_path.parent / "outside.txt"
    outside.write_text("outside", encoding="utf-8", newline="\n")
    result = await _materializer(store, assembly, tmp_path).materialize(
        agent="aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa", resolved=resolved
    )
    read_file = next(item for item in result.abilities if item.name == "read_file")
    outcome = await read_file.execute(
        make_call(arguments={"file_path": str(outside)}), make_services()
    )
    assert outcome.outcome.value == "failure"
    assert "Access denied" in outcome.data["error"]


async def test_manifest_scope_narrows_auto_approval_and_keeps_hitl_outside(store, tmp_path):
    """模板 allowed_paths 收窄自动批准范围；范围外按 require_hitl 转审批。"""
    (tmp_path / "src").mkdir()
    assembly, resolved = _resolved(AGENT_SCOPED_YAML)
    result = await _materializer(store, assembly, tmp_path).materialize(
        agent="aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa", resolved=resolved
    )
    read_file = next(item for item in result.abilities if item.name == "read_file")
    hook = read_file.get_hooks()[0]

    inside = make_call(member="read_file", arguments={"file_path": str(tmp_path / "src" / "a.txt")})
    inside = read_file.prepare_call(inside)
    assert await hook.should_trigger(inside, make_services()) is True
    assert (await hook.execute(inside, make_services(), None)).should_continue is True

    outside = make_call(member="read_file", arguments={"file_path": str(tmp_path / "other.txt")})
    outside = read_file.prepare_call(outside)
    pending = await hook.execute(outside, make_services(), None)
    assert pending.should_continue is False
    assert pending.requires_hitl is True


async def test_declared_hitl_without_narrowing_auto_approves_in_scope(store, tmp_path):
    """只声明 require_hitl、不收窄范围时，工作区内自动批准（HITL 降噪）。"""
    assembly, resolved = _resolved(AGENT_UNSCOPED_HITL_YAML)
    result = await _materializer(store, assembly, tmp_path).materialize(
        agent="aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa", resolved=resolved
    )
    read_file = next(item for item in result.abilities if item.name == "read_file")
    hook = read_file.get_hooks()[0]
    call = make_call(member="read_file", arguments={"file_path": str(tmp_path / "note.txt")})
    assert (await hook.execute(call, make_services(), None)).should_continue is True


async def test_projected_tool_name_maps_back_to_member_for_hooks(store, tmp_path):
    """表面工具名被限定后，内核 Hook 仍按成员身份裁决。"""
    assembly, resolved = _resolved(AGENT_SCOPED_YAML)
    result = await _materializer(store, assembly, tmp_path).materialize(
        agent="aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa", resolved=resolved
    )
    read_file = next(item for item in result.abilities if item.name == "read_file")
    from ghrah.ability.access.startup import ProjectedAbility

    renamed = ProjectedAbility(
        read_file._inner,
        tool_name="fs_read_file",
        member="read_file",
        tool_schema=read_file.bind_tool(),
    )
    hook = renamed.get_hooks()[0]
    call = make_call(member="read_file", arguments={"file_path": str(tmp_path / "outside.txt")})
    assert await hook.should_trigger(call, make_services()) is True
    assert (await hook.execute(call, make_services(), None)).requires_hitl is True


async def test_unbound_tool_is_rejected(store, tmp_path):
    """未选中（工具选择被移除）的引用不能执行，即使关系仍在。"""
    assembly, resolved = _resolved(AGENT_YAML)
    target = tmp_path / "note.txt"
    target.write_text("w1 content", encoding="utf-8", newline="\n")
    result = await _materializer(store, assembly, tmp_path).materialize(
        agent="aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa", resolved=resolved
    )
    read_file = next(item for item in result.abilities if item.name == "read_file")
    revision = await store.agent_revision(DEPLOY, "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa")
    await store.write_unbind_tool(
        DEPLOY,
        "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
        UnbindToolRequest(tool_name="read_file", expected_revision=revision),
    )
    outcome = await read_file.execute(
        make_call(arguments={"file_path": str(target)}), make_services()
    )
    assert outcome.outcome.value == "failure"
    assert "Access denied" in outcome.data["error"]


async def test_missing_resource_argument_is_rejected(store, tmp_path):
    """参数错误在接纳处失败，不进入执行实现。"""
    assembly, resolved = _resolved(AGENT_YAML)
    result = await _materializer(store, assembly, tmp_path).materialize(
        agent="aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa", resolved=resolved
    )
    read_file = next(item for item in result.abilities if item.name == "read_file")
    outcome = await read_file.execute(make_call(arguments={}), make_services())
    assert outcome.outcome.value == "failure"
    assert "Invalid arguments" in outcome.data["error"]


async def test_rebinding_tool_name_cannot_reuse_old_wrapper(store, tmp_path):
    """工具名改绑到别的成员后，旧包装对象不能按新绑定继续执行旧实现。"""
    assembly, resolved = _resolved(AGENT_YAML)
    target = tmp_path / "note.txt"
    target.write_text("w1 content", encoding="utf-8", newline="\n")
    materializer = _materializer(store, assembly, tmp_path)
    result = await materializer.materialize(
        agent="aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa", resolved=resolved
    )
    read_file = next(item for item in result.abilities if item.name == "read_file")
    revision = await store.agent_revision(DEPLOY, "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa")
    await store.write_unbind_tool(
        DEPLOY,
        "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
        UnbindToolRequest(tool_name="read_file", expected_revision=revision),
    )
    revision = await store.agent_revision(DEPLOY, "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa")
    await store.write_bind_tool(
        DEPLOY,
        "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
        BindToolRequest(
            alias="fs",
            member="list_directory",
            tool_name="read_file",
            expected_revision=revision,
        ),
    )
    projector = materializer.tool_table_projector("aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa", result)
    assert _without_system(await projector()) == ("list_directory",)
    outcome = await read_file.execute(
        make_call(arguments={"file_path": str(target)}),
        make_services(),
    )
    assert outcome.outcome.value == "failure"
    assert "Access denied" in outcome.data["error"]


async def test_core_member_is_admitted(store, tmp_path):
    """核心成员进入工具表后可以经过接纳层，不再一律 unavailable。"""
    assembly, resolved = _resolved(AGENT_CORE_YAML)
    result = await _materializer(store, assembly, tmp_path).materialize(
        agent="aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa", resolved=resolved
    )
    tool = next(item for item in result.abilities if item.name == "session_info")
    outcome = await tool.execute(make_call(arguments={}), make_services())
    error = str(outcome.data.get("error", ""))
    assert "backend is not supported by the admission layer" not in error


async def test_migrated_agent_starts_from_existing_facts_without_policy(store, tmp_path):
    """已迁移的存量 Agent 在未配置策略时按既有事实启动，不扩权也不撤销。"""
    from ghrah.ability.access import MigrationGrant, migrate_agent

    await migrate_agent(
        store,
        "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
        grants=[MigrationGrant(package="ghrah.fs", members=("read_file",))],
        workspace_root=str(tmp_path),
    )
    revision_before = await store.agent_revision(DEPLOY, "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa")
    assembly, resolved = _resolved(AGENT_YAML)

    result = await _materializer(store, assembly, tmp_path, policy=None).materialize(
        agent="aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa", resolved=resolved
    )

    # 模板还申请了 list_directory，但存量模式不自动扩权
    assert [binding.member for binding in _business_tools(result)] == ["read_file"]
    assert [item.name for item in _business_abilities(result)] == ["conversation", "read_file"]
    assert result.granted == ("core",)
    assert result.revoked == ()
    # 修订仍会因工具选择（bind）推进，但授权事实本身没有被改写
    assert await store.agent_revision(DEPLOY, "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa") >= revision_before
    records = await store.grants(DEPLOY, "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa")
    assert next(item for item in records if item.alias == "fs").source == "migration"
    assert next(item for item in records if item.alias == "fs").members == ("read_file",)
    assert list(
        _without_system(await store.tool_names(DEPLOY, "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"))
    ) == ["read_file"]


async def test_unconfigured_policy_without_facts_fails_closed(store, tmp_path):
    """没有策略也没有存量事实：不授予任何能力，启动显式失败。"""
    assembly, resolved = _resolved(AGENT_YAML)

    with pytest.raises(StartupGrantError, match="未配置启动授权策略"):
        await _materializer(store, assembly, tmp_path, policy=None).materialize(
            agent="aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa", resolved=resolved
        )


async def test_revoked_migrated_facts_do_not_resurrect_at_startup(store, tmp_path):
    """迁移后被撤销的授权不会在下次启动时被存量模式补回。"""
    from ghrah.ability.access import MigrationGrant, migrate_agent

    await migrate_agent(
        store,
        "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
        grants=[MigrationGrant(package="ghrah.fs", members=("read_file",))],
        workspace_root=str(tmp_path),
    )
    revision = await store.agent_revision(DEPLOY, "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa")
    await store.write_revoke(
        DEPLOY,
        "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
        RevokeAbilityRequest(alias="fs", expected_revision=revision),
    )
    assembly, resolved = _resolved(AGENT_YAML)

    with pytest.raises(StartupGrantError, match="未配置启动授权策略"):
        await _materializer(store, assembly, tmp_path, policy=None).materialize(
            agent="aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa", resolved=resolved
        )


async def test_run_change_rejects_wrapper_from_earlier_run(tmp_path: Path) -> None:
    """受信 run 变更后，旧运行留下的包装工具不能再借用新 run 执行。

    启动装配把 run 固定进调用身份；接纳时要求当前 run 与绑定值一致。
    否则“旧对象 + 新 run”会绕过运行代次变化继续执行。
    """
    current = {"run": "alice-run-1"}
    db = await AbilityAccessStore.open(
        tmp_path / "run.db",
        "project",
        operators=frozenset({"deployment"}),
        runs=lambda agent: current["run"],
    )
    try:
        assembly, resolved = _resolved(AGENT_YAML)
        materializer = _materializer(db, assembly, tmp_path)
        result = await materializer.materialize(
            agent="aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa", resolved=resolved
        )
        await materializer.bind_run("aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa", result)
        target = tmp_path / "note.txt"
        target.write_text("run content", encoding="utf-8", newline="\n")
        read_file = next(item for item in result.abilities if item.name == "read_file")
        projector = materializer.tool_table_projector("aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa", result)
        assert _without_system(await projector()) == ("list_directory", "read_file")

        first = await read_file.execute(
            make_call(arguments={"file_path": str(target)}), make_services()
        )
        assert first.outcome.value == "success"

        current["run"] = "alice-run-2"

        assert _without_system(await projector()) == ()
        stale = await read_file.execute(
            make_call(arguments={"file_path": str(target)}), make_services()
        )
        assert stale.outcome.value == "failure"
        assert "earlier run" in stale.data["error"]
    finally:
        await db.close()


async def test_tool_table_projector_tracks_revoke(store, tmp_path):
    """可见工具名由关系库投影重建：撤销后立即从投影消失。"""
    assembly, resolved = _resolved(AGENT_YAML)
    materializer = _materializer(store, assembly, tmp_path)
    result = await materializer.materialize(
        agent="aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa", resolved=resolved
    )
    projector = materializer.tool_table_projector("aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa", result)

    assert _without_system(await projector()) == ("list_directory", "read_file")

    revision = await store.agent_revision(DEPLOY, "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa")
    await store.write_revoke(
        DEPLOY,
        "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
        RevokeAbilityRequest(
            alias="fs", members=["operations/read_file"], expected_revision=revision
        ),
    )

    assert set(_without_system(await projector())) == {"list_directory"}


async def test_tool_table_projector_excludes_unselected_and_unavailable(store, tmp_path):
    """取消选择与显式降级都在下一轮移除，即使执行对象曾经物化。"""
    agent = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
    assembly, resolved = _resolved(AGENT_YAML)
    materializer = _materializer(store, assembly, tmp_path)
    result = await materializer.materialize(agent=agent, resolved=resolved)
    projector = materializer.tool_table_projector(agent, result)

    revision = await store.agent_revision(DEPLOY, agent)
    revision = await store.write_unbind_tool(
        DEPLOY,
        agent,
        UnbindToolRequest(tool_name="list_directory", expected_revision=revision),
    )
    assert _without_system(await projector()) == ("read_file",)

    revision = await store.write_grant(
        DEPLOY,
        agent,
        GrantAbilityRequest(
            alias="fs",
            instance_id="ghrah-fs",
            members=["list_directory", "read_file"],
            allowed_roots=[str(tmp_path)],
            axes=[MemberAxes(member="operations/read_file", available=False)],
            expected_revision=revision,
        ),
    )
    # 授权改写会清除旧选择；重新选择同一组执行对象以隔离可用性条件。
    for member in ("list_directory", "read_file"):
        revision = await store.write_bind_tool(
            DEPLOY,
            agent,
            BindToolRequest(
                alias="fs",
                member=member,
                tool_name=member,
                expected_revision=revision,
            ),
        )

    assert _without_system(await projector()) == ("list_directory",)


async def test_restored_member_without_execution_object_stays_out_of_projection(store, tmp_path):
    """初始不可用成员恢复授权后，仍须重新物化才能进入工具面。"""
    agent = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
    policy = GrantPolicy(
        rules=(GrantRule(package="ghrah.fs", operation="read_file", available=False),)
    )
    assembly, resolved = _resolved(AGENT_YAML)
    materializer = _materializer(store, assembly, tmp_path, policy)
    result = await materializer.materialize(agent=agent, resolved=resolved)
    projector = materializer.tool_table_projector(agent, result)

    assert {binding.member for binding in _business_tools(result)} == {
        "list_directory",
        "read_file",
    }
    assert "read_file" not in {ability.name for ability in result.abilities}
    assert _without_system(await projector()) == ("list_directory",)

    revision = await store.agent_revision(DEPLOY, agent)
    revision = await store.write_grant(
        DEPLOY,
        agent,
        GrantAbilityRequest(
            alias="fs",
            instance_id="ghrah-fs",
            members=["list_directory", "read_file"],
            allowed_roots=[str(tmp_path)],
            expected_revision=revision,
        ),
    )
    for member in ("list_directory", "read_file"):
        revision = await store.write_bind_tool(
            DEPLOY,
            agent,
            BindToolRequest(
                alias="fs",
                member=member,
                tool_name=member,
                expected_revision=revision,
            ),
        )

    assert _without_system(await projector()) == ("list_directory",)


async def test_online_query_discards_executor_when_binding_changes_during_assembly(store, tmp_path):
    """撤销后在相同名称重授时，旧装配结果仍属于旧关系修订。"""
    agent = "a" * 32
    assembly, resolved = _resolved(AGENT_YAML)
    _, seed = _resolved(AGENT_YAML.replace("ghrah.fs.read_file", "ghrah.cluster.query_agents"))
    materializer = _materializer(store, assembly, tmp_path)
    await materializer.materialize(agent="b" * 32, resolved=seed)
    target = await materializer.materialize(agent=agent, resolved=resolved)
    surface = target.abilities.tool_surface
    build = surface._build_online_query

    async def grant_and_bind(revision: int) -> None:
        revision = await store.write_grant(
            DEPLOY,
            agent,
            GrantAbilityRequest(
                alias="cluster",
                instance_id="ghrah-cluster",
                members=["query_agents"],
                expected_revision=revision,
            ),
        )
        await store.write_bind_tool(
            DEPLOY,
            agent,
            BindToolRequest(
                alias="cluster",
                member="query_agents",
                tool_name="query_agents",
                expected_revision=revision,
            ),
        )

    async def build_then_replace(fence):
        ability = await build(fence)
        revision = await store.write_revoke(
            DEPLOY,
            agent,
            RevokeAbilityRequest(
                alias="cluster", expected_revision=await store.agent_revision(DEPLOY, agent)
            ),
        )
        await grant_and_bind(revision)
        return ability

    await grant_and_bind(target.revision)
    registered = {}

    def register(ability):
        registered[ability.name] = ability
        return ability.name

    surface._build_online_query = build_then_replace
    await surface.sync_online_query(register, registered.__delitem__)
    assert not registered
    assert all(ability.name != "query_agents" for ability in target.abilities)

    surface._build_online_query = build
    await surface.sync_online_query(register, registered.__delitem__)
    assert list(registered) == ["query_agents"]


@pytest.mark.parametrize("auto_approve", [(), ("write_file",)])
async def test_readonly_template_blocks_write_at_effect_boundary(store, tmp_path, auto_approve):
    from ghrah.ability.execution.executor import LocalAbilityExecutor

    text = AGENT_YAML.replace(
        "  - ref: ghrah.fs.list_directory",
        "  - ref: ghrah.fs.write_file\n    permissions:\n      fs_read_only: true",
    )
    assembly, resolved = _resolved(text)
    materializer = _materializer(store, assembly, tmp_path, auto_approve_abilities=auto_approve)
    table = await materializer.materialize(
        agent="aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa", resolved=resolved
    )
    await materializer.bind_run("aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa", table)
    tool = next(t for t in table.abilities if t.name == "write_file")
    target = tmp_path / "readonly.txt"
    executor = LocalAbilityExecutor(
        "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa", hooks=tool.get_hooks(), hitl_timeout=0.01
    )
    result = await executor.execute_ability(
        tool,
        make_call(member="write_file", arguments={"file_path": str(target), "content": "x"}),
        make_services(),
    )
    assert result.outcome.value == "failure"
    assert not target.exists()
    assert "read" in result.data["error"].lower()


async def test_generic_template_hitl_is_preserved(store, tmp_path):
    text = AGENT_YAML[: AGENT_YAML.index("abilities:")] + (
        "abilities:\n  - type: conversation\n  - ref: ghrah.cluster.query_agents\n"
        "    permissions:\n      require_hitl: true\n"
    )
    assembly, resolved = _resolved(text)
    materializer = _materializer(store, assembly, tmp_path)
    table = await materializer.materialize(
        agent="aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa", resolved=resolved
    )
    tool = next(t for t in table.abilities if t.name == "query_agents")
    assert tool.get_hooks()


async def test_project_shell_cwd_is_checked_against_the_tool_grant(store, tmp_path):
    from ghrah.ability.execution.executor import LocalAbilityExecutor

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    cwd = outside

    async def project_cwd() -> str:
        return str(cwd)

    assembly, resolved = _resolved(
        AGENT_YAML[: AGENT_YAML.index("abilities:")]
        + "abilities:\n  - type: conversation\n  - ref: ghrah.shell.execute_command\n"
    )
    materializer = _materializer(store, assembly, workspace, shell_cwd_provider=project_cwd)
    table = await materializer.materialize(
        agent="aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa", resolved=resolved
    )
    tool = next(t for t in table.abilities if t.name == "execute_command")
    executor = LocalAbilityExecutor("shell", hooks=tool.get_hooks())
    call = make_call(member="execute_command", arguments={"command": "echo test"})
    services = make_services()

    for execute in (executor.execute_ability, executor.execute_routed):
        denied = await execute(tool, call, services)
        assert denied.outcome.value == "failure"
        assert "denied" in denied.data["error"].lower()
    direct = await tool.execute(call, services)
    assert direct.outcome.value == "failure"
    assert "denied" in direct.data["error"].lower()

    cwd = workspace
    allowed = await executor.execute_ability(tool, call, services)
    assert allowed.outcome.value == "success"
    assert allowed.data["working_dir"] == str(workspace)


async def test_confined_shell_denies_stale_read_roots_after_rebinding(store, tmp_path):
    from ghrah.ability.execution.shell import ConfinedShellRunner, ShellExecution

    agent = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
    nested = tmp_path / "nested"
    nested.mkdir()
    seen = []

    async def cwd() -> str:
        return str(nested)

    async def shell(command, directory, roots, excluded, write_roots):
        seen.append(roots)
        return ShellExecution(0, "ok", "")

    assembly, resolved = _resolved(
        AGENT_YAML[: AGENT_YAML.index("abilities:")]
        + "abilities:\n  - type: conversation\n  - ref: ghrah.shell.execute_command\n"
    )
    materializer = _materializer(
        store,
        assembly,
        tmp_path,
        shell_cwd_provider=cwd,
        command_runner=ConfinedShellRunner(shell),
    )
    table = await materializer.materialize(agent=agent, resolved=resolved)
    tool = next(item for item in table.abilities if item.name == "execute_command")
    binding = next(item for item in table.tools if item.member == "execute_command")
    call = make_call(member="execute_command", arguments={"command": "pwd"})
    services = make_services()
    assert (await tool.execute(call, services)).outcome.value == "success"

    grant = next(item for item in await store.grants(DEPLOY, agent) if item.alias == binding.alias)
    revision = await store.write_grant(
        DEPLOY,
        agent,
        GrantAbilityRequest(
            alias=grant.alias,
            instance_id=grant.instance_id,
            members=list(grant.members),
            allowed_roots=[str(nested)],
            expected_revision=await store.agent_revision(DEPLOY, agent),
        ),
    )
    await store.write_bind_tool(
        DEPLOY,
        agent,
        BindToolRequest(
            alias=binding.alias,
            member=binding.member,
            tool_name=binding.tool_name,
            expected_revision=revision,
        ),
    )
    denied = await tool.execute(call, services)
    assert denied.outcome.value == "failure"
    assert "Shell grant changed" in denied.data["error"]
    assert seen == [(str(tmp_path),)]


async def test_project_shell_cwd_inside_filesystem_roots_is_admitted(store, tmp_path):
    """项目 shell 目录落在部署文件根内时，shell 授予根必须覆盖它（事故回归）。

    多根形状是生产实际配置（工作区 + 项目仓库）；shell 的 ``working_dir`` 若
    未登记为路径资源，授予根会退化成只有工作区根，注入的项目目录必然越界。
    """
    from ghrah.ability.execution.executor import LocalAbilityExecutor

    agent = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
    workspace = tmp_path / "workspace"
    repo = tmp_path / "repo"
    outside = tmp_path / "outside"
    for path in (workspace, repo, outside):
        path.mkdir()
    roots = (str(workspace), str(repo))
    cwd = repo

    async def project_cwd() -> str:
        return str(cwd)

    assembly, resolved = _resolved(
        AGENT_YAML[: AGENT_YAML.index("abilities:")]
        + "abilities:\n  - type: conversation\n  - ref: ghrah.shell.execute_command\n"
    )
    materializer = _materializer(
        store,
        assembly,
        workspace,
        filesystem_roots=roots,
        shell_cwd_provider=project_cwd,
    )
    table = await materializer.materialize(agent=agent, resolved=resolved)
    tool = next(t for t in table.abilities if t.name == "execute_command")
    executor = LocalAbilityExecutor("shell", hooks=tool.get_hooks())
    call = make_call(member="execute_command", arguments={"command": "echo test"})
    services = make_services()

    record = next(record for record in await store.grants(DEPLOY, agent) if record.alias == "shell")
    assert set(record.roots) == set(roots)
    assert (await store.instance(record.instance_id))["root"] == str(tmp_path)

    allowed = await executor.execute_ability(tool, call, services)
    assert allowed.outcome.value == "success", allowed.data
    assert allowed.data["working_dir"] == str(repo)

    cwd = outside
    denied = await executor.execute_ability(tool, call, services)
    assert denied.outcome.value == "failure"
    assert "denied" in denied.data["error"].lower()


async def test_shell_grants_use_filesystem_roots_without_workspace_root(store, tmp_path):
    """只配置 filesystem_roots 时，路径资源成员按显式文件根授予而不是启动失败。"""
    repo = tmp_path / "repo"
    repo.mkdir()
    agent = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
    assembly, resolved = _resolved(
        AGENT_YAML[: AGENT_YAML.index("abilities:")]
        + "abilities:\n  - type: conversation\n  - ref: ghrah.shell.execute_command\n"
    )
    materializer = _materializer(store, assembly, None, filesystem_roots=(str(repo),))
    table = await materializer.materialize(agent=agent, resolved=resolved)
    assert any(t.name == "execute_command" for t in table.abilities)
    record = next(record for record in await store.grants(DEPLOY, agent) if record.alias == "shell")
    assert set(record.roots) == {str(repo)}
    assert (await store.instance(record.instance_id))["root"] == str(repo)


def _shell_manifest():
    """只申请 conversation + shell 的最小 Agent 声明。"""
    return _resolved(
        AGENT_YAML[: AGENT_YAML.index("abilities:")]
        + "abilities:\n  - type: conversation\n  - ref: ghrah.shell.execute_command\n"
    )


async def test_no_policy_instance_root_change_keeps_other_agents_facts(store, tmp_path):
    """无策略存量模式：实例根变化不撤销其它 Agent 的事实，各自由下次物化重建。

    无策略模式唯一的重建源就是关系库里的既有授予，而登记（可能触发实例切换
    撤销）发生在读取存量事实之前；撤销会让其它 Agent 既无法继续使用、也无从
    重建。这里锁定「惰性失效 + 各自重建」的语义。
    """
    agent_a = "a" * 32
    agent_b = "b" * 32
    workspace = tmp_path / "workspace"
    repo = tmp_path / "repo"
    workspace.mkdir()
    repo.mkdir()
    old_roots = (str(workspace),)
    new_roots = (str(workspace), str(repo))
    assembly, resolved = _shell_manifest()

    for agent in (agent_a, agent_b):
        await migrate_agent(
            store,
            agent,
            grants=[MigrationGrant(package="ghrah.shell", members=("execute_command",))],
            workspace_root=str(workspace),
            filesystem_roots=old_roots,
        )
        await _materializer(
            store, assembly, workspace, policy=None, filesystem_roots=old_roots
        ).materialize(agent=agent, resolved=resolved)

    changes = await store.changes(DEPLOY)
    before_seq = changes[-1]["seq"] if changes else 0

    # 实例根变化：workspace → commonpath(workspace, repo)
    table_a = await _materializer(
        store, assembly, workspace, policy=None, filesystem_roots=new_roots
    ).materialize(agent=agent_a, resolved=resolved)
    assert any(item.name == "execute_command" for item in table_a.abilities)

    new_changes = await store.changes(DEPLOY, after_seq=before_seq)
    assert not any(
        item["agent"] == agent_b and item["reason"] == "instance_changed" for item in new_changes
    )
    record_b = next(
        record for record in await store.grants(DEPLOY, agent_b) if record.alias == "shell"
    )
    assert set(record_b.roots) == set(old_roots)
    assert "execute_command" in await store.tool_names(DEPLOY, agent_b)

    # 另一个 Agent 下次物化时从保留事实重建，并按新实例根重写授予根
    table_b = await _materializer(
        store, assembly, workspace, policy=None, filesystem_roots=new_roots
    ).materialize(agent=agent_b, resolved=resolved)
    assert any(item.name == "execute_command" for item in table_b.abilities)
    record_b = next(
        record for record in await store.grants(DEPLOY, agent_b) if record.alias == "shell"
    )
    assert set(record_b.roots) == set(new_roots)


async def test_no_policy_single_package_spawn_survives_instance_change(store, tmp_path):
    """无策略 + 唯一能力包：实例根变化后再次物化不再启动失败（C1 形状）。"""
    agent = "c" * 32
    workspace = tmp_path / "workspace"
    repo = tmp_path / "repo"
    workspace.mkdir()
    repo.mkdir()
    assembly, resolved = _shell_manifest()

    await migrate_agent(
        store,
        agent,
        grants=[MigrationGrant(package="ghrah.shell", members=("execute_command",))],
        workspace_root=str(workspace),
        filesystem_roots=(str(workspace),),
    )
    await _materializer(
        store, assembly, workspace, policy=None, filesystem_roots=(str(workspace),)
    ).materialize(agent=agent, resolved=resolved)

    table = await _materializer(
        store, assembly, workspace, policy=None, filesystem_roots=(str(workspace), str(repo))
    ).materialize(agent=agent, resolved=resolved)
    assert any(item.name == "execute_command" for item in table.abilities)


async def test_policy_mode_instance_change_still_revokes_and_rebuilds(store, tmp_path):
    """有策略模式保持「跨 Agent 撤销 + 各自按模板重建」的原有语义。"""
    agent_a = "a" * 32
    agent_b = "b" * 32
    workspace = tmp_path / "workspace"
    repo = tmp_path / "repo"
    workspace.mkdir()
    repo.mkdir()
    old_roots = (str(workspace),)
    new_roots = (str(workspace), str(repo))
    assembly, resolved = _shell_manifest()

    for agent in (agent_a, agent_b):
        await _materializer(store, assembly, workspace, filesystem_roots=old_roots).materialize(
            agent=agent, resolved=resolved
        )

    changes = await store.changes(DEPLOY)
    before_seq = changes[-1]["seq"] if changes else 0

    await _materializer(store, assembly, workspace, filesystem_roots=new_roots).materialize(
        agent=agent_a, resolved=resolved
    )

    new_changes = await store.changes(DEPLOY, after_seq=before_seq)
    revoked_agents = {item["agent"] for item in new_changes if item["reason"] == "instance_changed"}
    assert {agent_a, agent_b} <= revoked_agents
    assert not any(record.alias == "shell" for record in await store.grants(DEPLOY, agent_b))

    table_b = await _materializer(
        store, assembly, workspace, filesystem_roots=new_roots
    ).materialize(agent=agent_b, resolved=resolved)
    assert any(item.name == "execute_command" for item in table_b.abilities)
    record_b = next(
        record for record in await store.grants(DEPLOY, agent_b) if record.alias == "shell"
    )
    assert set(record_b.roots) == set(new_roots)


async def test_no_policy_rebuild_filters_members_removed_in_new_version(store, tmp_path):
    """新版本删除成员时，存量事实按新定义过滤，不把不存在的成员写回关系库。"""
    agent = "d" * 32
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    await migrate_agent(
        store,
        agent,
        grants=[MigrationGrant(package="ghrah.shell", members=("execute_command",))],
        workspace_root=str(workspace),
        filesystem_roots=(str(workspace),),
    )
    # 构造「新版本已删除该成员」的实例事实：operations 为空。
    new_version = GrantInstance(
        alias="shell",
        package="ghrah.shell",
        instance_id="ghrah-shell",
        version_digest="sha256:new-version",
        definition={"operations": {}},
        allowed_roots=(str(workspace),),
    )
    records = await store.grants(DEPLOY, agent)
    desired = StartupGrantMaterializer._existing_desired(records, [new_version])
    assert desired == {}


async def test_shell_memory_reaches_hook_and_execution_recheck(store, tmp_path):
    from types import SimpleNamespace

    from ghrah.ability.execution.executor import LocalAbilityExecutor

    entries = [{"kind": "class", "key": "pnpm:script:lint"}]
    executed = []

    async def lookup():
        return entries

    async def run_command(*, command, cwd, timeout):
        executed.append(command)
        return SimpleNamespace(success=True, exit_code=0, stdout="ok", stderr="", timed_out=False)

    assembly, resolved = _resolved(
        AGENT_YAML[: AGENT_YAML.index("abilities:")]
        + "abilities:\n  - type: conversation\n  - ref: ghrah.shell.execute_command\n"
    )
    materializer = _materializer(
        store,
        assembly,
        tmp_path,
        shell_allow_lookup=lookup,
        command_runner=SimpleNamespace(execute_command=run_command),
        auto_approve_abilities=("execute_command",),
    )
    table = await materializer.materialize(
        agent="aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa", resolved=resolved
    )
    tool = next(t for t in table.abilities if t.name == "execute_command")
    executor = LocalAbilityExecutor("shell", hooks=tool.get_hooks())
    call = make_call(member="execute_command", arguments={"command": "pnpm run lint"})
    services = make_services()
    allowed = await executor.execute_ability(tool, call, services)
    assert allowed.outcome.value == "success"
    assert len(executed) == 1
    entries.clear()
    denied = await executor.execute_ability(tool, call, services)
    assert denied.outcome.value == "failure"
    assert len(executed) == 1


async def test_managed_directory_controls_file_and_shell_paths_on_each_run(store, tmp_path):
    from ghrah.ability.execution.directory import WorkingDirectory, WorkingDirectoryError

    assembly, resolved = _resolved(AGENT_YAML + "  - ref: ghrah.shell.execute_command\n")
    agent = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
    mount = tmp_path / "repo"
    nested = mount / "nested"
    nested.mkdir(parents=True)
    extra = tmp_path / "extra"
    extra.mkdir()
    (mount / "a.txt").write_text("inherited", encoding="utf-8")
    (nested / "a.txt").write_text("overridden", encoding="utf-8")
    (extra / "a.txt").write_text("independent", encoding="utf-8")
    saved = mount
    valid = True

    async def verify(_paths):
        if not valid:
            raise WorkingDirectoryError("Workspace mount is no longer registered")

    async def directory(_agent):
        return WorkingDirectory(saved, verify)

    materializer = _materializer(
        store,
        assembly,
        tmp_path,
        filesystem_roots=(str(mount), str(extra)),
        working_directory_provider=directory,
    )
    result = await materializer.materialize(agent=agent, resolved=resolved)
    services = make_services()
    read_file = next(tool for tool in result.abilities if tool.name == "read_file")
    command = next(tool for tool in result.abilities if tool.name == "execute_command")
    call = make_call(arguments={"file_path": "a.txt"})
    saved = nested
    first = await read_file.execute(call, services)
    assert first.outcome.value == "success" and "inherited" in first.data["content"]
    independent = await read_file.execute(
        make_call(arguments={"file_path": str(extra / "a.txt")}), services
    )
    assert independent.outcome.value == "success"
    executed = await command.execute(make_call(arguments={"command": "pwd -P"}), services)
    assert executed.outcome.value == "success"
    assert executed.data["stdout"].strip() == str(mount)
    overridden = await command.execute(
        make_call(arguments={"command": "pwd -P", "working_dir": "nested"}), services
    )
    assert overridden.data["working_dir"] == str(nested)

    binding = next(item for item in result.tools if item.member == "read_file")
    grant = next(item for item in await store.grants(DEPLOY, agent) if item.alias == binding.alias)
    await store.write_grant(
        DEPLOY,
        agent,
        GrantAbilityRequest(
            alias=grant.alias,
            instance_id=grant.instance_id,
            members=list(grant.members),
            allowed_roots=[str(nested)],
            expected_revision=await store.agent_revision(DEPLOY, agent),
        ),
    )

    restored = await materializer.materialize(agent=agent, resolved=resolved)
    read_file = next(tool for tool in restored.abilities if tool.name == "read_file")
    second = await read_file.execute(call, services)
    assert second.outcome.value == "success" and "overridden" in second.data["content"]
    grant = next(item for item in await store.grants(DEPLOY, agent) if item.alias == binding.alias)
    assert grant.roots == (str(nested),)
    valid = False
    rejected = await read_file.execute(call, services)
    assert rejected.outcome.value == "failure" and "no longer registered" in rejected.data["error"]
