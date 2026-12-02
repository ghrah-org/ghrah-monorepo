# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""安装包通过真实解析、授权、接纳执行；卸载后旧对象与再次启动均拒绝。"""

from __future__ import annotations

import asyncio
import shutil
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from _helpers import make_call, make_services, symlink_or_skip
from ghrah.protocol.views.core import AgentAssemblySpec

from ghrah.ability.access import (
    AbilityAccessStore,
    AccessError,
    AccessIdentity,
    GrantPolicy,
    GrantRule,
    StartupGrantMaterializer,
)
from ghrah.ability.assembly import AbilityAssembly, AbilityAssemblyError
from ghrah.ability.builtin.core.operations.load_skill import LoadSkillAbility
from ghrah.ability.execution.execution_services import ExecutionServices
from ghrah.ability.execution.invocation import OperationCall
from ghrah.ability.package.generate import build
from ghrah.ability.package.installer import AbilityInstaller
from ghrah.ability.package.provider import InstalledAbilityProvider
from ghrah.core.agents import AgentInstanceStore
from ghrah.core.agents.assembly import AssemblyError, resolve_assembly, resolve_members
from ghrah.core.agents.bindings import MemberBindingState
from ghrah.core.read.ability_catalog import build_package_groups
from ghrah.core.unit import CoreUnit, CoreUnitConfig
from ghrah.manifest.errors import ManifestValidationError
from ghrah.manifest.parser import parse_agent_manifest
from ghrah.types.results import ActionOutcome

AGENT = "a" * 32
ACTOR = AccessIdentity("project", "deployment", "control", True, "deployment")

AGENT_YAML = """\
manifest: agent
version: '2'
metadata: {namespace: demo, name: consumer, description: Installed operation consumer}
model: {endpoint_name: default}
system_prompt: Read the report.
abilities:
  - type: conversation
  - ref: acme.reports.render
"""

MODULE = """\
from pathlib import Path
from pydantic import BaseModel, ConfigDict
from ghrah.types.results import ActionResult, ActionOutcome

class Input(BaseModel):
    model_config = ConfigDict(extra="forbid")
    file_path: str = "memo.txt"

class Output(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str

SUMMARY = "Read a report"
TITLE = "Read report"
TAGS = []
EFFECTS = []
PERMISSIONS = {}
RESOURCES = {"paths": ["file_path"]}
TIMEOUT_MS = 1000

async def execute(call, services):
    return ActionResult(
        ActionOutcome.SUCCESS, {"text": Path(call.arguments["file_path"]).read_text()}
    )
"""


def _install(
    tmp_path: Path, module: str = MODULE, version: str = "1.0.0", *, helpers: dict | None = None
):
    """生成并安装一个最小包；源文本显式以 LF 写盘（生成器拒绝 CRLF）。"""
    source = tmp_path / f"source-{version}"
    (source / "operations").mkdir(parents=True)
    (source / "ability.yaml").write_text(
        "format: ghrah.ability-definition\nschema_version: '1'\n"
        f"identity: {{namespace: acme, name: reports, version: {version}}}\n"
        "title: Reports\ndescription: Installed reports\n",
        encoding="utf-8",
        newline="\n",
    )
    (source / "operations" / "render.py").write_text(module, encoding="utf-8", newline="\n")
    for name, text in (helpers or {}).items():
        (source / "operations" / name).write_text(text, encoding="utf-8", newline="\n")
    build(source)
    installer = AbilityInstaller(tmp_path / "installed")
    installer.install(source)
    return installer, source


@pytest.fixture
async def store(tmp_path):
    db = await AbilityAccessStore.open(
        tmp_path / "project.db",
        "project",
        operators=frozenset({"deployment"}),
        runs=lambda agent: "run-one",
    )
    try:
        yield db
    finally:
        await db.close()


async def _materialize(store, tmp_path, installer, *, policy=GrantPolicy()):
    assembly = AbilityAssembly.select("builtin", install_root=str(installer.root))
    resolved = assembly.source.resolver().resolve(parse_agent_manifest(AGENT_YAML))
    materializer = StartupGrantMaterializer(
        store=store,
        source=assembly.source,
        actor=ACTOR,
        policy=policy,
        workspace_root=str(tmp_path),
    )
    result = await materializer.materialize(agent=AGENT, resolved=resolved)
    await materializer.bind_run(AGENT, result)
    tool = next(item for item in result.abilities if item.name == "render")
    return assembly, materializer, result, tool


async def test_installed_operation_survives_source_removal_and_uninstall_invalidates(
    store, tmp_path
):
    installer, source = _install(tmp_path)
    shutil.rmtree(source)
    (tmp_path / "memo.txt").write_text("real installed result", encoding="utf-8", newline="\n")
    assembly, materializer, result, tool = await _materialize(store, tmp_path, installer)
    assert tool.member_reference.version_digest.startswith("sha256:")
    instance = await store.instance(tool.member_reference.instance_id)
    assert instance["root"] == str(tmp_path)
    assert (
        instance["digest"] == installer.store.resolve("acme.reports", "1.0.0").lock.package_digest
    )
    assert (
        tool.bind_tool()["function"]["parameters"]["properties"]["file_path"]["default"]
        == "memo.txt"
    )
    response = await tool.execute(OperationCall(tool_call_id="call-one"), ExecutionServices())
    assert response.outcome == ActionOutcome.SUCCESS
    assert response.data == {"text": "real installed result"}
    assert set(await materializer.tool_table_projector(AGENT, result)()) == {
        "render",
        "search_tools",
        "describe_tool",
        "execute_tool",
        "bind_member",
        "unbind_member",
    }

    installer.uninstall("acme.reports", "1.0.0")
    response = await tool.execute(OperationCall(), ExecutionServices())
    assert response.outcome == ActionOutcome.FAILURE
    assert "not available" in response.data["error"]
    assert set(await materializer.tool_table_projector(AGENT, result)()) == {
        "search_tools",
        "describe_tool",
        "execute_tool",
        "bind_member",
        "unbind_member",
    }
    view = await store.view(ACTOR, AGENT)
    assert (
        next(node for node in view.abilities if node.alias == "reports").operations[0].availability
        == "unavailable"
    )
    assert await store.grants(ACTOR, AGENT)  # 授予事实和审计保留。
    with pytest.raises(ManifestValidationError, match="version_not_installed"):
        await materializer.materialize(
            agent=AGENT,
            resolved=assembly.source.resolver().resolve(parse_agent_manifest(AGENT_YAML)),
        )


@pytest.mark.parametrize(
    "arguments", [{"file_path": "../escape.txt"}, {"file_path": 42}, {"extra": 1}]
)
async def test_path_escape_and_invalid_input_have_no_effect(store, tmp_path, arguments):
    installer, _ = _install(tmp_path)
    _, _, _, tool = await _materialize(store, tmp_path, installer)
    response = await tool.execute(OperationCall(arguments=arguments), ExecutionServices())
    assert response.outcome == ActionOutcome.FAILURE
    assert not (tmp_path.parent / "escape.txt").exists()


async def test_effective_denied_path_is_checked_before_approval(store, tmp_path):
    module = MODULE.replace("PERMISSIONS = {}", 'PERMISSIONS = {"denied_paths": ["secret"]}')
    installer, _ = _install(tmp_path, module)
    _, _, _, tool = await _materialize(store, tmp_path, installer)
    response = tool.check_call(
        OperationCall(arguments={"file_path": "secret/data.txt"}), ExecutionServices()
    )
    assert response.outcome == ActionOutcome.FAILURE
    assert "denied paths" in response.data["error"]


async def test_symlink_escape_is_rejected(store, tmp_path):
    installer, _ = _install(tmp_path)
    symlink_or_skip(tmp_path / "escape", tmp_path.parent, target_is_directory=True)
    _, _, _, tool = await _materialize(store, tmp_path, installer)
    response = await tool.execute(
        OperationCall(arguments={"file_path": "escape/file.txt"}), ExecutionServices()
    )
    assert response.outcome == ActionOutcome.FAILURE


async def test_no_policy_does_not_grant_or_import(store, tmp_path):
    marker = tmp_path / "imported"
    installer, _ = _install(tmp_path, MODULE + f"\nPath({str(marker)!r}).touch()\n")
    marker.unlink()  # build 在发布侧 import；安装和声明解析不 import。
    assembly = AbilityAssembly.select("builtin", install_root=str(installer.root))
    resolved = assembly.source.resolver().resolve(parse_agent_manifest(AGENT_YAML))
    assert not marker.exists()
    materializer = StartupGrantMaterializer(
        store=store, source=assembly.source, actor=ACTOR, policy=None, workspace_root=str(tmp_path)
    )
    with pytest.raises(Exception, match="未配置启动授权"):
        await materializer.materialize(agent=AGENT, resolved=resolved)
    assert not marker.exists()


@pytest.mark.parametrize(
    "entry", ["def execute(call, services):", "async def execute(other, services):"]
)
async def test_invalid_entry_is_refused_at_runtime(store, tmp_path, entry):
    installer, _ = _install(tmp_path, MODULE.replace("async def execute(call, services):", entry))
    with pytest.raises(ManifestValidationError, match="execute"):
        await _materialize(store, tmp_path, installer)


async def test_bad_output_is_failure(store, tmp_path):
    module = MODULE.replace(
        '{"text": Path(call.arguments["file_path"]).read_text()}', '{"wrong": 1}'
    )
    installer, _ = _install(tmp_path, module)
    _, _, _, tool = await _materialize(store, tmp_path, installer)
    response = await tool.execute(OperationCall(), ExecutionServices())
    assert response.outcome == ActionOutcome.FAILURE
    assert "Output" in response.data["error"]


async def test_timeout_and_cancellation_propagation(store, tmp_path):
    module = MODULE.replace("TIMEOUT_MS = 1000", "TIMEOUT_MS = 10").replace(
        "async def execute(call, services):",
        "async def execute(call, services):\n    import asyncio\n    await asyncio.sleep(10)",
    )
    installer, _ = _install(tmp_path, module)
    _, _, _, tool = await _materialize(store, tmp_path, installer)
    response = await tool.execute(OperationCall(), ExecutionServices())
    assert "effects may have occurred" in response.data["error"]
    task = asyncio.create_task(tool.execute(OperationCall(), ExecutionServices()))
    await asyncio.sleep(0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


@pytest.mark.parametrize("damage", ["lock", "code"])
def test_missing_lock_or_tampered_code_is_refused(tmp_path, damage):
    installer, _ = _install(tmp_path)
    item = installer.store.resolve("acme.reports", "1.0.0")
    if damage == "lock":
        item.lock_path.unlink()
    else:
        (item.root / "operations" / "render.py").write_text(
            "raise RuntimeError('tampered')", newline="\n"
        )
    with pytest.raises(ManifestValidationError, match="校验失败"):
        InstalledAbilityProvider(installer.root).capture("acme.reports")


def test_multiple_versions_require_selection_and_do_not_replace_existing_binding(tmp_path):
    installer, _ = _install(tmp_path)
    provider = InstalledAbilityProvider(installer.root)
    original = provider.capture("acme.reports")
    _install(tmp_path, version="2.0.0")
    assert provider.capture("acme.reports").digest == original.digest
    fresh = InstalledAbilityProvider(installer.root)
    with pytest.raises(ManifestValidationError, match="显式 select_version"):
        fresh.capture("acme.reports")
    fresh.select_version("acme.reports", "2.0.0")
    assert fresh.capture("acme.reports").definition().identity.version == "2.0.0"


def test_install_root_is_explicit_and_rejected_in_legacy(tmp_path):
    with pytest.raises(AbilityAssemblyError, match="builtin"):
        AbilityAssembly.select("legacy", install_root=str(tmp_path))
    with pytest.raises(ValueError, match="绝对路径"):
        AbilityAssembly.select("builtin", install_root="relative")
    assert AbilityAssembly.select("builtin").source.packages is None


def test_assembly_selects_each_installed_version_and_expands_a_pinned_package(tmp_path):
    installer, _ = _install(tmp_path, version="0.2.0", helpers={"legacy.py": MODULE})
    _install(tmp_path, version="0.3.0", helpers={"presentation.py": MODULE})
    source = AbilityAssembly.select("builtin", install_root=str(installer.root)).source

    for version in ("0.2.0", "0.3.0"):
        item = {"member": "acme.reports.render", "version": version}
        assert resolve_members(source, [item])[0].package_version == version

    whole = {"member": "acme.reports", "version": "0.2.0", "whole_container": True}
    assert {
        (item.ability_name, item.package_version) for item in resolve_members(source, [whole])
    } == {("acme.reports.render", "0.2.0"), ("acme.reports.legacy", "0.2.0")}

    item = {"member": "acme.reports.render"}
    assert resolve_members(source, [item])[0].package_version == "0.3.0"


def test_assembly_fallback_is_independent_of_provider_selection(tmp_path):
    installer, _ = _install(tmp_path, version="0.2.0", helpers={"legacy.py": MODULE})
    _install(tmp_path, version="0.3.0", helpers={"presentation.py": MODULE})
    source = AbilityAssembly.select("builtin", install_root=str(installer.root)).source
    source.packages.select_version("acme.reports", "0.2.0")

    whole = {"member": "acme.reports", "whole_container": True}
    expected = {("acme.reports.render", "0.3.0"), ("acme.reports.presentation", "0.3.0")}
    assert {
        (ability.ability_name, ability.package_version)
        for ability in resolve_members(source, [whole])
    } == expected

    manifest = parse_agent_manifest(AGENT_YAML.replace("acme.reports.render", "acme.reports"))
    resolved = source.resolver().resolve(manifest)
    assert {
        (ability.ability_name, ability.package_version)
        for ability in resolved.abilities
        if ability.package_version is not None
    } == expected
    selected = source.packages.capture("acme.reports").definition()
    assert selected.identity.version == "0.2.0"

    installer.store.resolve("acme.reports", "0.3.0").lock_path.unlink()
    with pytest.raises(AssemblyError, match="package_verification_failed"):
        resolve_members(source, [whole])


def test_assembly_reports_expected_and_installed_versions(tmp_path):
    installer, _ = _install(tmp_path, version="0.2.0")
    _install(tmp_path, version="0.3.0")
    source = AbilityAssembly.select("builtin", install_root=str(installer.root)).source

    item = {"member": "acme.reports.render", "version": "1.0.0"}
    with pytest.raises(AssemblyError) as failed:
        resolve_members(source, [item])
    message = str(failed.value)
    assert "member=acme.reports.render" in message
    assert "expected_version=1.0.0" in message
    assert "installed_versions=[0.2.0, 0.3.0]" in message
    assert str(tmp_path) not in message


async def test_core_snapshot_freezes_the_assembly_version_and_reuses_it_on_restore(
    store, tmp_path, monkeypatch
):
    installer, _ = _install(tmp_path, version="0.2.0")
    assembly = AbilityAssembly.select("builtin", install_root=str(installer.root))
    unit = CoreUnit(CoreUnitConfig(project_id="project"))
    instances = AgentInstanceStore(tmp_path / "agents.sqlite3")
    await instances.start()
    materializer = StartupGrantMaterializer(
        store=store,
        source=assembly.source,
        actor=ACTOR,
        policy=GrantPolicy(),
        workspace_root=str(tmp_path),
    )
    observed = []

    async def spawn(resolved):
        request = resolved.abilities[0].requested_permissions
        assert request is not None and request.fs_write is False
        result = await materializer.materialize(agent=resolved.config.agent_id, resolved=resolved)
        operation = next(item for item in result.abilities if item.name == "render")
        observed.append(operation.member_reference.version_digest)
        return {"success": True, "data": {"agent_id": resolved.config.agent_id}}

    monkeypatch.setattr(unit, "_assembly", assembly)
    monkeypatch.setattr(unit, "_agent_instances", instances)
    monkeypatch.setattr(unit, "_startup_materializer", materializer)
    monkeypatch.setattr(unit, "_spawn_resolved", spawn)
    spec = {
        "name": "reporter",
        "config": {
            "model": {"endpoint_name": "default"},
            "prompt": {"system_prompt": "Read a report."},
            "limits": {"max_iterations": 10, "communication_timeout": 300},
        },
        "members": [
            {
                "member": "acme.reports",
                "whole_container": True,
                "permissions": {"fs_write": False},
                "axes": {"visible": True, "available": True},
            }
        ],
    }

    try:
        result = await unit.handle_command("create_agent_assembly", {"spec": spec}, None)
        assert result["success"], result
        agent = result["data"]["agent_id"]
        record = await instances.get(agent)
        (item,) = record.members
        digest = installer.store.resolve("acme.reports", "0.2.0").lock.package_digest
        assert item["member"] == "acme.reports.render"
        assert item["version"] == "0.2.0"
        assert item["package_digest"] == digest
        assert item["permissions"] == {"fs_write": False}
        assert item["axes"] == {"visible": True, "bind": True}
        assert (await MemberBindingState(lambda: instances).members(agent))[0].version == "0.2.0"

        _install(tmp_path, version="0.3.0")
        resume = {"spec": {"name": "reporter", "agent_id": agent}}
        result = await unit.handle_command("create_agent_assembly", resume, None)
        assert result["success"], result
        assert observed == [digest, digest]

        stale = {**item, "package_digest": "sha256:" + "0" * 64}
        await instances.save(
            agent_id=agent, name=record.name, config=record.config, members=[stale]
        )
        result = await unit.handle_command("create_agent_assembly", resume, None)
        assert not result["success"]
        assert "snapshot_digest_changed" in result["error"]

        # 存量未钉版记录只有在关系库能证明版本与摘要时才可恢复。
        old = {
            key: value
            for key, value in item.items()
            if key not in {"version", "package_digest", "data"}
        }
        await instances.save(agent_id=agent, name=record.name, config=record.config, members=[old])
        assert (await unit.handle_command("create_agent_assembly", resume, None))["success"]
        assert (await instances.get(agent)).members[0]["package_digest"] == digest
        assert observed == [digest, digest, digest]

        monkeypatch.setattr(unit, "_startup_materializer", None)
        await instances.save(agent_id=agent, name=record.name, config=record.config, members=[old])
        result = await unit.handle_command("create_agent_assembly", resume, None)
        assert not result["success"]
        assert "snapshot_version_unproven" in result["error"]
        assert "installed_versions=[0.2.0, 0.3.0]" in result["error"]
        assert observed == [digest, digest, digest]

        async def list_agents():
            return []

        monkeypatch.setattr(unit, "_supervisor", SimpleNamespace(list_agents=list_agents))
        monkeypatch.setattr(unit, "_startup_materializer", materializer)
        spec["members"][0]["version"] = "0.3.0"
        result = await unit.handle_command(
            "update_agent_assembly", {"agent_id": agent, "spec": spec}, None
        )
        assert result["success"], result
        updated = (await instances.get(agent)).members[0]
        assert updated["version"] == "0.3.0"
        assert updated["package_digest"] == observed[-1] != digest
    finally:
        await instances.close()


async def test_pinned_versions_materialize_together_and_survive_another_agent_start(
    store, tmp_path
):
    installer, _ = _install(tmp_path, helpers={"legacy.py": MODULE})
    _install(
        tmp_path,
        MODULE.replace('TITLE = "Read report"', 'TITLE = "New report"'),
        version="2.0.0",
        helpers={"presentation.py": MODULE},
    )
    source = AbilityAssembly.select("builtin", install_root=str(installer.root)).source
    materializer = StartupGrantMaterializer(
        store=store,
        source=source,
        actor=ACTOR,
        policy=GrantPolicy(
            rules=(GrantRule(package="acme.reports", agent="c" * 32, operation="render"),)
        ),
        workspace_root=str(tmp_path),
    )
    versions = {
        item.version: item.lock.package_digest
        for item in installer.store.versions_of("acme.reports")
        if item.lock is not None
    }
    old = {"member": "acme.reports.legacy", "version": "1.0.0"}
    new = {"member": "acme.reports.presentation", "version": "2.0.0"}

    async def start(agent, members):
        spec = AgentAssemblySpec.model_validate(
            {
                "name": f"reporter-{agent[0]}",
                "config": {
                    "model": {"endpoint_name": "default"},
                    "prompt": {"system_prompt": "Read a report."},
                    "limits": {"max_iterations": 10, "communication_timeout": 300},
                },
                "members": members,
            }
        )
        resolved = resolve_assembly(spec, source)
        result = await materializer.materialize(agent=agent, resolved=resolved)
        return {
            tool.member: tool.member_reference
            for tool in result.abilities
            if getattr(tool, "name", "") in {"legacy", "presentation", "render"}
        }

    historic = await start(AGENT, [old])
    latest = await start("b" * 32, [new])
    assert historic["legacy"].version_digest == versions["1.0.0"]
    assert latest["presentation"].version_digest == versions["2.0.0"]
    assert historic["legacy"].instance_id != latest["presentation"].instance_id
    assert any(grant.alias == "reports" for grant in await store.grants(ACTOR, AGENT))

    common = {"member": "acme.reports.render", "version": "1.0.0"}
    mixed = await start("c" * 32, [old, new, common])
    assert mixed["legacy"].version_digest == versions["1.0.0"]
    assert mixed["presentation"].version_digest == versions["2.0.0"]
    assert mixed["render"].version_digest == versions["1.0.0"]
    assert mixed["legacy"].alias != mixed["presentation"].alias
    assert (await start(AGENT, [old]))["legacy"].instance_id == historic["legacy"].instance_id
    assert any(grant.alias == "reports" for grant in await store.grants(ACTOR, "b" * 32))

    catalog = await build_package_groups(
        str(installer.root),
        store=store,
        operator=ACTOR,
        project_id="project",
        agent_id="c" * 32,
    )
    group = next(group for group in catalog.groups if group.full_name == "acme.reports")
    assert {
        row.version: row.agent.alias
        for row in group.versions
        if row.agent is not None and row.agent.granted
    } == {
        "1.0.0": mixed["legacy"].alias,
        "2.0.0": mixed["presentation"].alias,
    }

    assert (
        source.load_ability("acme.reports.render", version="1.0.0").metadata.title == "Read report"
    )
    assert (
        source.load_ability("acme.reports.render", version="2.0.0").metadata.title == "New report"
    )
    assert (
        source.load_ability("acme.reports.render", version="1.0.0").metadata.title == "Read report"
    )
    with pytest.raises(ManifestValidationError, match="显式 select_version"):
        source.load_ability("acme.reports.render")


async def test_helper_imports_are_isolated_between_versions(tmp_path):
    module = (
        MODULE.replace(
            '{"text": Path(call.arguments["file_path"]).read_text()}', '{"text": MARKER}'
        )
        + "\nfrom _shared import MARKER\n"
    )
    installer, _ = _install(tmp_path, module, helpers={"_shared.py": "MARKER = 'one'\n"})
    _install(tmp_path, module, version="2.0.0", helpers={"_shared.py": "MARKER = 'two'\n"})
    provider = InstalledAbilityProvider(installer.root)
    previous = sys.modules.get("_shared")
    before = list(sys.path)
    for version, expected in (("1.0.0", "one"), ("2.0.0", "two")):
        captured = provider.capture("acme.reports", version=version)
        tool = provider.create_operation("acme.reports", "render", captured.digest)
        result = await tool.execute(OperationCall(), ExecutionServices())
        assert result.data == {"text": expected}
    assert sys.path == before
    assert sys.modules.get("_shared") is previous


async def test_nested_input_schema_is_preserved_in_authorized_tool(store, tmp_path):
    module = MODULE.replace(
        "class Input(BaseModel):",
        'class Options(BaseModel):\n    model_config = ConfigDict(extra="forbid")\n'
        "    count: int\n\nclass Input(BaseModel):",
    ).replace(
        '    file_path: str = "memo.txt"',
        '    file_path: str = "memo.txt"\n    options: Options | None = None',
    )
    installer, _ = _install(tmp_path, module)
    (tmp_path / "memo.txt").write_text("nested", encoding="utf-8", newline="\n")
    _, _, _, tool = await _materialize(store, tmp_path, installer)
    assert "Options" in tool.bind_tool()["function"]["parameters"]["$defs"]
    result = await tool.execute(
        OperationCall(arguments={"options": {"count": 1}}), ExecutionServices()
    )
    assert result.data == {"text": "nested"}


async def test_installed_content_only_package_uses_granted_content_service(store, tmp_path):
    source = tmp_path / "source"
    shutil.copytree(Path(__file__).parent / "fixtures/builder", source)
    build(source)
    installer = AbilityInstaller(tmp_path / "installed")
    installer.install(source)
    shutil.rmtree(source)
    assembly = AbilityAssembly.select("builtin", install_root=str(installer.root))
    resolved = assembly.source.resolver().resolve(
        parse_agent_manifest(AGENT_YAML.replace("  - ref: acme.reports.render\n", ""))
    )
    materializer = StartupGrantMaterializer(
        store=store,
        source=assembly.source,
        actor=ACTOR,
        policy=GrantPolicy(rules=(GrantRule(package="fixtures.builder"),)),
        workspace_root=str(tmp_path),
    )
    result = await materializer.materialize(agent=AGENT, resolved=resolved)
    await materializer.bind_run(AGENT, result)
    content = result.abilities.ability_content
    member = "skill/ability-package-development-guide"
    assert (await content.read("builder", member)).content
    installer.uninstall("fixtures.builder", "0.1.0")
    with pytest.raises(AccessError) as refused:
        await content.read("builder", member)
    assert refused.value.code == "unavailable"
    for name in (
        "builder/ability-package-development-guide",
        "ability-package-development-guide",
        "fixtures/builder/0.1.0/skills/ability-package-development-guide/SKILL.md",
    ):
        failure = await LoadSkillAbility().execute(
            make_call(
                project_id="project", agent=AGENT, run="run-one", arguments={"full_name": name}
            ),
            make_services(ability_content=content),
        )
        assert failure.outcome == ActionOutcome.FAILURE
        assert failure.data["full_name"] == "builder/ability-package-development-guide"
        assert failure.data["reason"] == "package_missing"
        assert str(tmp_path) not in str(failure.data)

    assert (await store.view(ACTOR, AGENT)).abilities[0].availability == "unavailable"


async def test_missing_lock_rejects_reselection_of_existing_instance(store, tmp_path):
    installer, _ = _install(tmp_path)
    _, _, _, tool = await _materialize(store, tmp_path, installer)
    instance_id = tool.member_reference.instance_id
    instance = await store.instance(instance_id)
    installer.store.resolve("acme.reports", "1.0.0").lock_path.unlink()
    with pytest.raises(AccessError) as refused:
        await store.select_instance(
            ACTOR,
            instance_id,
            instance["digest"],
            tmp_path,
            expected_revision=instance["revision"],
        )
    assert refused.value.code == "unavailable"


async def test_external_admission_without_provider_stays_closed(store, tmp_path):
    from ghrah.protocol.ability_tree import GrantAbilityRequest

    installer, _ = _install(tmp_path)
    version = InstalledAbilityProvider(installer.root).capture("acme.reports")
    await store.commit_version(ACTOR, version)
    await store.select_instance(ACTOR, "reports", version.digest, tmp_path)
    await store.ensure_agent(ACTOR, AGENT)
    await store.grant(
        ACTOR,
        AGENT,
        GrantAbilityRequest(
            alias="reports",
            instance_id="reports",
            whole_container=True,
            allowed_roots=[str(tmp_path)],
            expected_revision=0,
        ),
    )
    actor = AccessIdentity("project", AGENT, "run-one")
    fence = await store.resolve(actor, "reports", "render")
    with pytest.raises(AccessError) as refused:
        await store.admit(actor, fence, {"file_path": "memo.txt"})
    assert refused.value.code == "unavailable"


async def test_external_package_cannot_shadow_builtin_alias(store, tmp_path):
    """两个命名空间里的同名包不能覆盖同一个 Agent 局部别名。"""
    from ghrah.ability.access import StartupGrantError

    installer, source = _install(tmp_path)
    definition = source / "ability.yaml"
    definition.write_text(
        definition.read_text(encoding="utf-8").replace("name: reports", "name: fs"),
        encoding="utf-8",
        newline="\n",
    )
    build(source)
    installer.install(source)
    assembly = AbilityAssembly.select("builtin", install_root=str(installer.root))
    manifest = parse_agent_manifest(
        AGENT_YAML.replace(
            "  - ref: acme.reports.render", "  - ref: acme.fs.render\n  - ref: ghrah.fs.read_file"
        )
    )
    materializer = StartupGrantMaterializer(
        store=store,
        source=assembly.source,
        actor=ACTOR,
        policy=GrantPolicy(),
        workspace_root=str(tmp_path),
    )
    with pytest.raises(StartupGrantError, match="别名冲突"):
        await materializer.materialize(
            agent=AGENT, resolved=assembly.source.resolver().resolve(manifest)
        )


async def test_same_member_in_two_packages_routes_by_qualified_name(store, tmp_path):
    """真实安装和 Agent 循环验证限定名绑定到各自的包，而非只检查命名函数。"""
    from ast import literal_eval
    from dataclasses import replace

    import yaml
    from _helpers import ToolScriptedLLM

    from ghrah.ability.member import Member
    from ghrah.agents.builder import AgentBuilder
    from ghrah.chat.content import ToolCallBlock
    from ghrah.core.agents import AgentInstanceStore
    from ghrah.core.agents.bindings import MemberBindingState
    from ghrah.core.message import AgentMessage, MessageType

    first_module = MODULE.replace(
        'Path(call.arguments["file_path"]).read_text()', '"first package"'
    )
    installer, source = _install(tmp_path, first_module)
    second = tmp_path / "other-source"
    shutil.copytree(source, second)
    path = second / "ability.yaml"
    data = yaml.safe_load(path.read_text())
    data["identity"]["name"] = "other"
    path.write_text(yaml.safe_dump(data), encoding="utf-8", newline="\n")
    (second / "operations/render.py").write_text(
        first_module.replace("first package", "second package"), encoding="utf-8", newline="\n"
    )
    build(second)
    installer.install(second)
    assembly = AbilityAssembly.select("builtin", install_root=str(installer.root))
    manifest = AGENT_YAML + "  - ref: acme.other.render\nsurface: {mode: progressive}\n"
    resolved = assembly.source.resolver().resolve(parse_agent_manifest(manifest))
    resolved.config = replace(resolved.config, agent_id=AGENT, workspace_root=str(tmp_path))
    instance_store = AgentInstanceStore(tmp_path / "agents.sqlite3")
    await instance_store.start()
    materializer = StartupGrantMaterializer(
        store=store,
        source=assembly.source,
        actor=ACTOR,
        policy=GrantPolicy(),
        workspace_root=str(tmp_path),
        binding_state=MemberBindingState(lambda: instance_store),
    )
    try:
        table = await materializer.materialize(agent=AGENT, resolved=resolved)
        await materializer.bind_run(AGENT, table)
        # 可见但未绑定：两个同名成员都应在发现面里，且按限定名区分。
        await instance_store.save(
            agent_id=AGENT,
            name="consumer",
            config={},
            members=[
                Member.reference(
                    member="acme.reports.render", type="operation", bind=False
                ).to_wire(),
                Member.reference(
                    member="acme.other.render", type="operation", bind=False
                ).to_wire(),
            ],
        )
        names = {binding.tool_name for binding in table.tools}
        assert {"reports__render", "other__render"} <= names and "render" not in names
        model = ToolScriptedLLM(
            [
                [ToolCallBlock(id="search", name="search_tools", arguments={})],
                [
                    ToolCallBlock(
                        id="first",
                        name="execute_tool",
                        arguments={"name": "reports__render", "arguments": {}},
                    )
                ],
                [
                    ToolCallBlock(
                        id="second",
                        name="execute_tool",
                        arguments={"name": "other__render", "arguments": {}},
                    )
                ],
            ]
        )
        agent = AgentBuilder.from_config(
            resolved.config,
            abilities=table.abilities,
            llm_factory=lambda _: model,
            persistence_factory=lambda _: None,
        )
        await agent.receive(
            AgentMessage(
                sender="user",
                recipient="consumer",
                content="Use both reports",
                type=MessageType.CHAT,
            )
        )
        results = {
            block.tool_call_id: block.content
            for message in model.calls[-1]
            for block in message.content_blocks
            if getattr(block, "tool_call_id", None)
        }
        assert literal_eval(results["first"])["text"] == "first package"
        assert literal_eval(results["second"])["text"] == "second package"
        assert {row["name"] for row in literal_eval(results["search"])["data"]} == {
            "reports__render",
            "other__render",
        }
    finally:
        await materializer.close_agent_resources(AGENT)
        await instance_store.close()
