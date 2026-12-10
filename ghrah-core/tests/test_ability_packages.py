from contextlib import closing
from dataclasses import replace
from pathlib import Path
from runpy import run_path

import pytest
import yaml
from ghrah.ability.builtin.fs_tools import WORKSPACE_READ_TOOLS, FilesystemScope, FilesystemTools
from ghrah.ability.package import library as library_module
from ghrah.ability.package.sources import capture_packages
from ghrah.ability.records import AbilityPackage, ToolSpec
from ghrah.agents.managed_effects import DIRECTED_SEND
from ghrah_core import open_core
from ghrah_core.ability.builtin.core_tools import core_tools
from ghrah_core.ability.package.digest import collect_files, tree_digest
from ghrah_core.ability.package.library import AbilityLibrary
from ghrah_core.ability.package.lock import InstallSource, McpLock, read_lock, write_lock
from ghrah_core.ability_records import ToolRef
from ghrah_core.agent_directory import AgentTemplate
from ghrah_core.errors import CoreError


@pytest.fixture
def install_fixture():
    return run_path(str(Path(__file__).parent / "fixtures/install_ability.py"))["install_fixture"]


def test_only_builtin_workspace_reads_are_available_to_managed_turns(tmp_path, monkeypatch):
    async def approve(*_):
        return True

    async def workspace(_run):
        pytest.fail("发布阶段不应读取 Agent 的运行范围")

    write = ToolRef("ghrah.fs", "0.1.0", "write_file")
    scopes = {"agent": FilesystemScope(tmp_path, writable=True)}
    with open_core(tmp_path / "core.sqlite3") as core:
        with closing(
            AbilityLibrary(core, None, core_tools, filesystem=FilesystemTools(scopes, approve))
        ):
            assert all(core.abilities.managed_declarable(ref) for ref in WORKSPACE_READ_TOOLS)
            assert core.abilities.managed_declarable(write)
            assert not any(core.abilities.trusted_managed(ref) for ref in WORKSPACE_READ_TOOLS)
        filesystem = FilesystemTools(
            scopes, approve, workspace=workspace, workspace_active=lambda _agent: True
        )
        with closing(AbilityLibrary(core, None, core_tools, filesystem=filesystem)) as library:
            assert all(core.abilities.trusted_managed(ref) for ref in WORKSPACE_READ_TOOLS)
            assert core.abilities.executable(write)
            assert not core.abilities.trusted_managed(write)
            available, rows = capture_packages(None)
            shadowed = tuple(
                replace(row, origin="installed", shadowed_builtin=True)
                if (row.full_name, row.version) == (write.package, write.version)
                else row
                for row in rows
            )
            monkeypatch.setattr(
                library_module, "capture_packages", lambda _root: (available, shadowed)
            )
            assert library.reload()
            assert not any(core.abilities.trusted_managed(ref) for ref in WORKSPACE_READ_TOOLS)
            assert not any(core.abilities.managed_declarable(ref) for ref in WORKSPACE_READ_TOOLS)


async def test_installed_versions_load_verified_python_and_skill(tmp_path, install_fixture):
    root = tmp_path / "installed"
    older_path = install_fixture(root, "0.2.0")
    install_fixture(root, "0.10.0")
    database = tmp_path / "core.sqlite3"
    with open_core(database, templates=(AgentTemplate("local"),)) as core:
        library = AbilityLibrary(core, root, core_tools)
        try:
            groups = library.groups()
            assert groups["format"] == "ghrah.ability-control.package-groups.v1"
            assert groups["installed_available"]
            assert [group["full_name"] for group in groups["groups"]] == [
                "example.report",
                "ghrah.ability-builder",
                "ghrah.cluster",
                "ghrah.core",
                "ghrah.fs",
                "ghrah.human_input",
                "ghrah.project_message",
                "ghrah.shell",
            ]
            external = groups["groups"][0]
            assert external["latest_version"] == "0.10.0"
            assert [row["version"] for row in external["versions"]] == ["0.2.0", "0.10.0"]
            assert external["skills"] == ["report-guide", "review-guide"]
            assert external["operations"] == ["render"]
            assert all(group["latest_version"] is None for group in groups["groups"][1:])
            operations = groups["groups"][3]["versions"][0]
            assert "conversation" in operations["operations"]
            assert {"conversation", "end_task"} <= set(operations["grantable_operations"])

            agent = core.agents.create("甲", "local")
            run = core.agents.attach_run(agent.agent_id, "run-1")
            for idx, version in enumerate(("0.2.0", "0.10.0")):
                ref = ToolRef("example.report", version, "render")
                core.abilities.grant(agent.agent_id, ref)
                tool = core.abilities.bind(agent.agent_id, f"render_{idx}", ref)
                assert await core.abilities.execute(run, tool, {"text": "a"}) == {
                    "text": version + "a"
                }

            older = next(tool for tool in core.abilities.tools(run) if tool.name == "render_0")
            helper = older_path / "operations/_helper.py"
            helper.write_text("PREFIX = 'changed'\n")
            with pytest.raises(CoreError, match="摘要已改变"):
                await core.abilities.execute(run, older, {"text": "a"})
            library.reload()
            assert library.groups()["groups"][0]["versions"][0]["problem"] == "lock_digest_mismatch"
            assert [tool.name for tool in core.abilities.tools(run)] == ["render_1"]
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
        library = AbilityLibrary(core, root, core_tools)
        try:
            assert library.groups()["groups"][0]["versions"][0]["problem"] == "definition_changed"
            assert all(
                row.name != "render_0"
                for row in core.abilities.tools(core.agents.attach_run(agent.agent_id, "run-2"))
            )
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


def test_v1_installed_definitions_and_mcp_snapshots_keep_their_member_types(
    tmp_path, install_fixture
):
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
    definition.write_text(yaml.safe_dump(raw))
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
    (mcp / "ability.yaml").write_text(yaml.safe_dump(raw))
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
    with open_core(tmp_path / "core.sqlite3") as core:
        library = AbilityLibrary(core, root, core_tools)
        try:
            operation_ref = ToolRef("example.report", "1.0.0", "render")
            mcp_ref = ToolRef("mcp.demo", "1.0.0", "render")
            assert library.member(operation_ref)["type"] == "operation"
            assert library.member_status(operation_ref) == "operation"
            assert library.member(mcp_ref)["data"]["tool"] == "remote_render"
            assert library.member(mcp_ref)["type"] == "mcp"
            assert library.member_status(mcp_ref) is None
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
    info = ToolRef(builtin.full_name, builtin.version, "session_info")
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


def test_only_hosted_builtin_directed_message_is_trusted_for_managed_effects(tmp_path, monkeypatch):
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

            _, rows = capture_packages(None)
            shadowed = tuple(
                replace(row, origin="installed", shadowed_builtin=True)
                if (row.full_name, row.version) == (DIRECTED_SEND.package, DIRECTED_SEND.version)
                else row
                for row in rows
            )
            monkeypatch.setattr(library_module, "capture_packages", lambda _root: (True, shadowed))
            assert library.reload()
            assert not core.abilities.trusted_managed_effect(DIRECTED_SEND)
