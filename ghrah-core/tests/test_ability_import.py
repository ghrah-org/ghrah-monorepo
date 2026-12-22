from contextlib import closing
from pathlib import Path
from zipfile import ZipFile

import pytest
from ghrah.builtin_abilities import core_tools
from ghrah.legacy.ability.package.definition import definition_from_data
from ghrah.legacy.ability.package.import_mcp import McpDeclaration
from ghrah.legacy.ability.package.installer import PreparedPackage, install_package, prepare_archive
from ghrah.legacy.ability.package.library import AbilityLibrary
from ghrah.legacy.ability.package.lock import read_lock
from ghrah.legacy.ability.package.schema_fields import DEFAULT_EXECUTION
from ghrah.legacy.ability.records import ToolRef
from ghrah.legacy.agents.entity.directory import AgentTemplate
from ghrah.legacy.core import open_core
from ghrah.legacy.errors import CoreError


def _archive(tmp_path: Path, name: str, unpacked: str, entries: dict[str, str]):
    path = tmp_path / name
    with ZipFile(path, "w") as archive:
        for filename, contents in entries.items():
            archive.writestr(filename, contents)
    return prepare_archive(path, tmp_path / unpacked, name)


def test_import_legacy_operation_without_running_source(tmp_path):
    prepared = _archive(
        tmp_path,
        "example.report-v0.1.0.zip",
        "source",
        {
            "wrapper/operations/render.py": """\
from pydantic import BaseModel, ConfigDict, Field

TITLE = "Render"
SUMMARY = "Render text"

class Input(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str = Field(min_length=1)

class Output(BaseModel):
    model_config = ConfigDict(extra="forbid")
    result: list[str]

raise RuntimeError("安装时不应执行源码")
""",
        },
    )
    assert isinstance(prepared, PreparedPackage)
    operation = prepared.definition.operations["render"]
    assert operation.input_schema["properties"]["text"]["minLength"] == 1
    assert operation.output_schema["properties"]["result"]["items"] == {"type": "string"}
    root = tmp_path / "versions"
    assert install_package(root, prepared)["full_name"] == "example.report"
    assert install_package(root, prepared)["already_installed"] is True
    version = root / "example/report/0.1.0"
    original = (version / operation.entry.path).read_bytes()
    (prepared.source / operation.entry.path).write_bytes(original + b"\n# changed\n")
    different = _archive(
        tmp_path,
        "example.report.zip",
        "different",
        {"operations/render.py": (prepared.source / operation.entry.path).read_text()},
    )
    assert isinstance(different, PreparedPackage)
    with pytest.raises(CoreError) as error:
        install_package(root, different)
    assert error.value.code == "CONFLICT"
    assert (version / operation.entry.path).read_bytes() == original
    assert (
        read_lock(version.parent / "0.1.0.lock.yaml").package_digest == prepared.lock.package_digest
    )


def test_reject_archive_with_missing_skill_description(tmp_path):
    with pytest.raises(CoreError) as error:
        _archive(tmp_path, "note.zip", "unpacked", {"SKILL.md": "---\nname: note\n---\n# Note\n"})
    assert error.value.code == "INVALID_PACKAGE"


def test_mcp_archive_is_read_as_declaration(tmp_path):
    result = _archive(
        tmp_path,
        "demo.zip",
        "source",
        {
            "nested/ability.yaml": """\
format: ghrah.ability-definition
schema_version: '1'
origin: mcp
identity: {namespace: mcp, name: demo, version: 1.0.0}
title: Demo
description: Demo MCP
mcp: {server: demo}
members: {}
"""
        },
    )
    assert isinstance(result, McpDeclaration)
    assert result.server == "demo"


def test_skill_only_package_supplies_content_without_a_tool(tmp_path):
    prepared = _archive(
        tmp_path,
        "note.zip",
        "source",
        {"SKILL.md": "---\nname: note\ndescription: Note body\n---\n# Note\n"},
    )
    root = tmp_path / "installed"
    install_package(root, prepared)
    ref = ToolRef("note", "0.1.0", "note")
    with (
        open_core(tmp_path / "core.sqlite3", templates=(AgentTemplate("local"),)) as core,
        closing(AbilityLibrary(core, root, core_tools)) as library,
    ):
        agent = core.agents.create("甲", "local")
        state = library.state(ref)
        assert state.kind == "skill" and state.grantable and state.available
        assert not core.abilities.registry.declares(ref) and not core.abilities.registry.online(ref)
        assert not state.has_tool_entry and not state.declarable and not state.executable
        assert library.member_status(ref) == "skill"
        assert library.member_status(ref, agent.agent_id) is None
        core.abilities.grant(agent.agent_id, ref)
        assert "# Note" in library.skill(agent.agent_id, ref)["content"]
        with pytest.raises(CoreError, match="Skill 没有工具入口"):
            core.abilities.bind(agent.agent_id, "note", ref)


def test_v2_legacy_mcp_member_normalizes_to_source_field():
    data = {
        "format": "ghrah.ability-definition",
        "schema_version": "2",
        "origin": "mcp",
        "identity": {"namespace": "mcp", "name": "demo", "version": "1.0.0"},
        "title": "Demo",
        "description": "Demo MCP",
        "mcp": {"server": "demo"},
        "members": [
            {
                "namespace": "mcp",
                "name": "demo",
                "member": "mcp.demo.proof",
                "type": "mcp",
                "version": "1.0.0",
                "ability_type": "external",
                "axes": {"visible": False, "available": True},
                "data": {
                    "title": "Proof",
                    "description": "Proof",
                    "server": "demo",
                    "tool": "remote-proof",
                    "input_schema": {},
                    "output_schema": {},
                    "execution": DEFAULT_EXECUTION,
                },
            }
        ],
    }
    old = definition_from_data(data, source="legacy")
    (member,) = old.to_members()
    normalized = member.to_wire()
    assert normalized["type"] == "operation" and "axes" not in normalized
    assert normalized["data"]["mcp"] == {"server": "demo", "tool": "remote-proof"}
    assert old == definition_from_data({**data, "members": [normalized]}, source="canonical")
