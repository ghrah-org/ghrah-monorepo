from pathlib import Path
from zipfile import ZipFile

import pytest
from ghrah.ability.package.import_mcp import McpDeclaration
from ghrah.ability.package.installer import PreparedPackage, install_package, prepare_archive
from ghrah.ability.package.lock import read_lock
from ghrah.errors import CoreError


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
