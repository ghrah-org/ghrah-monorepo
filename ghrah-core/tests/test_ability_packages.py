import hashlib
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from runpy import run_path

import pytest
import yaml
from ghrah.builtin_abilities import core_tools
from ghrah.legacy.ability.component_tools import ComponentAbility
from ghrah.legacy.ability.execution.trust import ExecutablePin
from ghrah.legacy.ability.package.digest import (
    collect_files,
    tree_digest,
)
from ghrah.legacy.ability.package.library import AbilityLibrary
from ghrah.legacy.ability.package.lock import (
    InstallSource,
    McpLock,
    read_lock,
    write_lock,
)
from ghrah.legacy.ability.package.sources import capture_packages
from ghrah.legacy.ability.records import (
    AbilityPackage,
    ToolRef,
    ToolSpec,
)
from ghrah.legacy.agents.entity.directory import AgentTemplate
from ghrah.legacy.agents.entity.managed_effects import DIRECTED_SEND
from ghrah.legacy.core import open_core
from ghrah.legacy.errors import CoreError


@pytest.fixture
def install_fixture():
    return run_path(str(Path(__file__).parent / "fixtures/install_ability.py"))["install_fixture"]


def test_core_without_subject_has_no_workspace_package(tmp_path):
    with (
        open_core(tmp_path / "core.sqlite3") as core,
        closing(AbilityLibrary(core, None, core_tools)),
    ):
        ref = ToolRef("ghrah.fs", "0.1.0", "read_file")
        assert not core.abilities.catalog.has_member(ref)
        assert not core.abilities.managed_declarable(ref)


async def test_installed_versions_load_verified_python_and_skill(tmp_path, install_fixture):
    root = tmp_path / "installed"
    older_path = install_fixture(root, "0.2.0")
    newer_path = install_fixture(root, "0.10.0")
    pins = frozenset(
        ExecutablePin(
            ToolRef("example.report", path.name, "render"), tree_digest(collect_files(path))
        )
        for path in (older_path, newer_path)
    )
    database = tmp_path / "core.sqlite3"
    with open_core(database, templates=(AgentTemplate("local"),)) as core:
        library = AbilityLibrary(core, root, core_tools, python_readonly=pins)
        try:
            groups = library.groups()
            assert groups["format"] == "ghrah.ability-control.package-groups.v1"
            assert groups["installed_available"]
            assert [group["full_name"] for group in groups["groups"]] == [
                "example.report",
                "ghrah.ability-builder",
                "ghrah.cluster",
                "ghrah.core",
                "ghrah.human_input",
                "ghrah.project_message",
            ]
            external = groups["groups"][0]
            assert external["latest_version"] == "0.10.0"
            assert [row["version"] for row in external["versions"]] == ["0.2.0", "0.10.0"]
            assert external["skills"] == ["report-guide", "review-guide"]
            assert external["operations"] == ["render"]
            for row, package_root in zip(
                external["versions"], (older_path, newer_path), strict=True
            ):
                assert row["package_root"] == str(package_root.resolve())
                assert row["files"] == collect_files(package_root)
            assert all(group["latest_version"] is None for group in groups["groups"][1:])
            builtin_group = groups["groups"][3]
            operations = builtin_group["versions"][0]
            assert "conversation" in operations["operations"]
            assert {"conversation", "end_task"} <= set(operations["grantable_operations"])
            builtin_root = Path(builtin_group["versions"][0]["package_root"])
            assert builtin_root.is_absolute() and builtin_root.is_dir()
            assert operations["files"] == collect_files(builtin_root)
            assert "ability.yaml" in operations["files"]

            agent = core.agents.create("甲", "local")
            run = core.agents.attach_run(agent.agent_id, "run-1")
            for idx, version in enumerate(("0.2.0", "0.10.0")):
                ref = ToolRef("example.report", version, "render")
                assert library.member_status(ref, agent.agent_id) is None
                core.abilities.grant(agent.agent_id, ref)
                assert library.member_status(ref, agent.agent_id) == "operation"
                tool = core.abilities.bind(agent.agent_id, f"render_{idx}", ref)
                assert await core.abilities.execute(run, tool, {"text": "a"}) == {
                    "text": version + "a"
                }

            older = next(tool for tool in core.abilities.tools(run) if tool.name == "render_0")
            helper = older_path / "operations/_helper.py"
            helper.write_text("PREFIX = 'changed'\n", encoding="utf-8", newline="\n")
            with pytest.raises(CoreError, match="摘要已改变"):
                await core.abilities.execute(run, older, {"text": "a"})
            library.reload()
            assert library.groups()["groups"][0]["versions"][0]["problem"] == "lock_digest_mismatch"
            assert library.member_status(older.ref, agent.agent_id) is None
            assert library.member(older.ref)["problem"] == "lock_digest_mismatch"
            assert core.abilities.explain(agent.agent_id, older.ref).allowed
            with pytest.raises(CoreError) as missing:
                core.abilities.tools(run)
            assert missing.value.code == "BOUND_MEMBER_MISSING"
            assert "example.report@0.2.0/example.report.render" in str(missing.value)
            lock_path = older_path.parent / "0.2.0.lock.yaml"
            files = collect_files(older_path)
            write_lock(
                lock_path,
                replace(read_lock(lock_path), files=files, package_digest=tree_digest(files)),
            )
            library.reload()
            assert library.groups()["groups"][0]["versions"][0]["problem"] == "definition_changed"

            skill = ToolRef("example.report", "0.10.0", "report-guide")
            with pytest.raises(CoreError, match="未获授权"):
                library.skill(agent.agent_id, skill)
            core.abilities.grant(agent.agent_id, skill)
            assert "包内技能正文" in library.skill(agent.agent_id, skill)["content"]
        finally:
            library.close()

    with open_core(database) as core:
        library = AbilityLibrary(core, root, core_tools, python_readonly=pins)
        try:
            assert library.groups()["groups"][0]["versions"][0]["problem"] == "definition_changed"
            with pytest.raises(CoreError) as missing:
                core.abilities.tools(core.agents.attach_run(agent.agent_id, "run-2"))
            assert missing.value.code == "BOUND_MEMBER_MISSING"
            assert "example.report@0.2.0/example.report.render" in str(missing.value)
        finally:
            library.close()


def test_missing_install_lock_is_visible_but_cannot_be_used(tmp_path, install_fixture):
    root = tmp_path / "installed"
    path = install_fixture(root, "1.0.0")
    (path.parent / "1.0.0.lock.yaml").unlink()
    with open_core(tmp_path / "core.sqlite3") as core:
        library = AbilityLibrary(core, root, core_tools)
        try:
            row = library.groups()["groups"][0]["versions"][0]
            assert (row["problem"], row["lock_state"]) == ("lock_missing", "missing")
            assert row["operations"] == ["render"]
            assert library.member_status(ToolRef("example.report", "1.0.0", "render")) is None
        finally:
            library.close()


def test_v1_installed_definitions_and_mcp_snapshots_share_operation_type(tmp_path, install_fixture):
    root = tmp_path / "installed"
    path = install_fixture(root, "1.0.0")
    definition = path / "ability.yaml"
    raw = yaml.safe_load(definition.read_text())
    schema = raw["members"][0]["data"]["input_schema"]
    raw["schema_version"] = "1"
    raw["members"] = {
        "operations": {
            "render": {
                "title": "Render",
                "description": "渲染测试报告",
                "input_schema": schema,
                "output_schema": schema,
                "entry": "operations/render.py",
            }
        },
    }
    definition.write_text(yaml.safe_dump(raw), encoding="utf-8", newline="\n")
    lock_file = path.parent / "1.0.0.lock.yaml"
    original = read_lock(lock_file)
    files = collect_files(path)
    write_lock(lock_file, replace(original, files=files, package_digest=tree_digest(files)))

    mcp = root / "mcp" / "demo" / "1.0.0"
    mcp.mkdir(parents=True)
    raw["identity"] = {"namespace": "mcp", "name": "demo", "version": "1.0.0"}
    raw["origin"] = "mcp"
    raw["mcp"] = {"server": "demo"}
    operation = raw["members"]["operations"]["render"]
    del operation["entry"]
    operation["mcp"] = {"server": "demo", "tool": "remote_render", "read_only": True}
    (mcp / "ability.yaml").write_text(yaml.safe_dump(raw), encoding="utf-8", newline="\n")
    files = collect_files(mcp)
    write_lock(
        mcp.parent / "1.0.0.lock.yaml",
        replace(
            original,
            files=files,
            package_digest=tree_digest(files),
            source=InstallSource("mcp"),
            mcp=McpLock(fetched_at=original.installed_at, stale=False),
        ),
    )
    with open_core(tmp_path / "core.sqlite3", templates=(AgentTemplate("local"),)) as core:
        library = AbilityLibrary(core, root, core_tools)
        try:
            operation_ref = ToolRef("example.report", "1.0.0", "render")
            mcp_ref = ToolRef("mcp.demo", "1.0.0", "render")
            assert library.member(operation_ref)["type"] == "operation"
            assert library.member_status(operation_ref) == "operation"
            member = library.member(mcp_ref)
            assert member["data"]["mcp"]["tool"] == "remote_render"
            assert member["type"] == "operation" and member["member_source"] == "mcp"
            assert member["grantable"] and not member["executable"] and not member["declarable"]
            assert "axes" not in member
            agent = core.agents.create("甲", "local")
            assert library.member_status(mcp_ref, agent.agent_id) is None
            core.abilities.apply_template_grants(agent.agent_id, (mcp_ref,))
            assert library.member_status(mcp_ref, agent.agent_id) == "operation"
            core.abilities.revoke(agent.agent_id, mcp_ref)
            core.abilities.apply_template_grants(agent.agent_id, (mcp_ref,))
            assert library.member_status(mcp_ref, agent.agent_id) is None
            assert not core.abilities.granted_members(agent.agent_id)
            assert library.member_status(mcp_ref) == "operation"
        finally:
            library.close()


def test_core_catalog_recovers_previously_omitted_members_without_resetting_grants(tmp_path):
    _, rows = capture_packages(None)
    builtin = next(row for row in rows if row.full_name == "ghrah.core")
    old_members = tuple(
        ToolSpec(key, operation.description, operation.input_schema)
        for key, operation in builtin.definition.operations.items()
        if operation.expose and key != "end_task"
    )
    database = tmp_path / "core.sqlite3"
    info = ToolRef(builtin.full_name, builtin.version, "branch_info")
    with open_core(database, templates=(AgentTemplate("local"),)) as core:
        core.abilities.catalog.install(
            AbilityPackage(builtin.full_name, builtin.version, old_members), digest=builtin.digest
        )
        agent = core.agents.create("甲", "local")
        core.abilities.grant(agent.agent_id, info)
        original = core.abilities.bind(agent.agent_id, "info", info)

    with open_core(database) as core, closing(AbilityLibrary(core, None, core_tools)) as library:
        run = core.agents.attach_run(agent.agent_id, "restart")
        assert core.abilities.tools(run) == (original,)
        assert (
            core.abilities.catalog.version_digest(builtin.full_name, builtin.version)
            == builtin.digest
        )
        for key in ("conversation", "end_task"):
            ref = ToolRef(builtin.full_name, builtin.version, key)
            assert library.member(ref)["registered"] is True
            assert not core.abilities.explain(agent.agent_id, ref).allowed


def test_only_hosted_builtin_directed_message_is_trusted_for_managed_effects(tmp_path):
    async def send(_run, _arguments):
        return None

    def builtin(core, library):
        return {**core_tools(core, library), DIRECTED_SEND: send}

    with open_core(tmp_path / "core.sqlite3") as core:
        with closing(AbilityLibrary(core, None, core_tools)) as library:
            assert library.member(DIRECTED_SEND)["registered"]
            assert not core.abilities.trusted_managed_effect(DIRECTED_SEND)

        with closing(AbilityLibrary(core, None, builtin)) as library:
            assert library.member_status(DIRECTED_SEND) == "operation"
            assert core.abilities.trusted_managed_effect(DIRECTED_SEND)
            assert not core.abilities.trusted_managed_effect(
                ToolRef("ghrah.cluster", "0.1.0", "send_message")
            )


def test_installed_identity_cannot_replace_builtin_on_first_load(tmp_path, install_fixture):
    root = tmp_path / "installed"
    source = install_fixture(root, "0.1.0")
    index = source / "ability.yaml"
    raw = yaml.safe_load(index.read_text())
    raw["identity"].update(namespace="ghrah", name="core")
    for member in raw["members"]:
        member.update(namespace="ghrah", name="core")
        member["member"] = member["member"].replace("example.report.", "ghrah.core.")
        member["data"]["path"] = member["data"]["path"].replace("example/report/", "ghrah/core/")
    index.write_text(yaml.safe_dump(raw), encoding="utf-8", newline="\n")
    files = collect_files(source)
    lock = read_lock(source.parent / "0.1.0.lock.yaml")
    target = root / "ghrah/core/0.1.0"
    target.parent.mkdir(parents=True)
    source.rename(target)
    write_lock(
        target.parent / "0.1.0.lock.yaml",
        replace(lock, files=files, package_digest=tree_digest(files)),
    )

    with (
        open_core(tmp_path / "core.sqlite3") as core,
        closing(AbilityLibrary(core, root, core_tools)) as library,
    ):
        info = ToolRef("ghrah.core", "0.1.0", "branch_info")
        assert library.member(info)["member_source"] == "builtin"
        assert core.abilities.managed_declarable(info)
        assert not core.abilities.catalog.has_member(ToolRef("ghrah.core", "0.1.0", "render"))


COMPONENT_DEFINITION = b"""
format: ghrah.ability-definition
schema_version: '1'
identity: {namespace: demo, name: tools, version: '0.1.0'}
title: Example component
description: Test the component Ability contract.
members:
  operations:
    echo:
      title: Echo
      description: Return a supplied value.
      entry: operations/echo.py
      input_schema:
        type: object
        properties: {value: {type: string}}
        required: [value]
        additionalProperties: false
      output_schema:
        type: object
        properties: {value: {type: string}}
        required: [value]
        additionalProperties: false
      execution: {mode: request, timeout_ms: 1000, cancellation: cooperative,
                  on_revoke: drain, retry: never}
"""


def test_package_groups_expose_component_definition_location(tmp_path):
    workspace = tmp_path / "workspace-abilities"
    workspace.mkdir()
    definition_path = workspace / "ability.yaml"
    definition_path.write_bytes(COMPONENT_DEFINITION)
    digest = f"sha256:{hashlib.sha256(COMPONENT_DEFINITION).hexdigest()}"
    source = ComponentAbility(
        "demo.tools",
        "0.1.0",
        digest,
        "demo.echo.service",
        "demo.echo/v1",
        ("echo",),
    )
    with (
        open_core(tmp_path / "core.sqlite3") as core,
        closing(AbilityLibrary(core, None, core_tools)) as library,
    ):
        assert core.abilities.component_tools.register_definition(
            source, COMPONENT_DEFINITION, definition_path=definition_path
        )
        groups = library.groups()["groups"]
        group = next(item for item in groups if item["full_name"] == "demo.tools")
        row = group["versions"][0]
        assert row["origin"] == "component"
        assert row["package_root"] == str(workspace.resolve())
        assert row["files"] == {"ability.yaml": digest}
        assert row["package_digest"] == tree_digest({"ability.yaml": digest})
