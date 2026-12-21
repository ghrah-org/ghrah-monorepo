"""用部署指定的 MCP 服务生成 Ability 快照。"""

import hashlib
import re
from collections.abc import Collection
from dataclasses import dataclass
from pathlib import Path

import yaml
from ghrah.legacy.ability.package.definition import (
    AbilityDefinition,
    AbilityIdentity,
    parse_definition,
)
from ghrah.legacy.ability.package.errors import ManifestValidationError
from mcp.types import Tool

RESERVED = {"search_tools", "describe_tool", "execute_tool", "run_script"}


@dataclass(frozen=True, slots=True)
class McpDeclaration:
    """上传包内的 MCP 声明，服务名由 Core 部署配置解析。"""

    source: Path
    header: dict
    server: str
    filename: str


def read_mcp_declaration(source: Path, header: dict, filename: str) -> McpDeclaration:
    """校验声明头和包内容，成员由服务重新发现。"""
    if {item.relative_to(source).as_posix() for item in source.rglob("*")} != {"ability.yaml"}:
        raise ManifestValidationError("MCP 声明包只能包含 ability.yaml")
    if header.get("format") != "ghrah.ability-definition" or header.get("schema_version") not in {
        "1",
        "2",
    }:
        raise ManifestValidationError("MCP 声明只支持 v1 与 v2")
    expected = {"format", "schema_version", "origin", "identity", "title", "description", "mcp"}
    if set(header) - {"members"} != expected or not all(
        isinstance(header[field], str) and header[field].strip()
        for field in ("title", "description")
    ):
        raise ManifestValidationError("MCP 声明头无效")
    identity = AbilityIdentity.model_validate(header["identity"])
    declared = header["mcp"]
    if (
        identity.namespace != "mcp"
        or not identity.name
        or not isinstance(declared, dict)
        or declared.keys() != {"server"}
        or not isinstance(declared["server"], str)
        or not declared["server"].strip()
    ):
        raise ManifestValidationError("MCP 声明需要明确的包名和服务名")
    header = {key: value for key, value in header.items() if key != "members"}
    return McpDeclaration(source, header, declared["server"], filename)


def _tool_key(name: str, used: Collection[str]) -> str:
    key = re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_") or "mcp_tool"
    if not key[0].isalpha() or key in RESERVED:
        key = "mcp_" + key
    if len(key) > 64 or key in used:
        key = key[:54] + "__" + hashlib.sha256(name.encode()).hexdigest()[:8]
    if key in used:
        raise ManifestValidationError("MCP 工具键重复")
    return key


def create_mcp_snapshot(declaration: McpDeclaration, tools: list[Tool]) -> AbilityDefinition:
    """把服务发现的工具写为来源为 MCP 的 Operation。"""
    if not tools or len({tool.name for tool in tools}) != len(tools):
        raise ManifestValidationError("MCP 服务没有工具或返回了重复的工具名")
    operations = {}
    for tool in sorted(tools, key=lambda item: item.name):
        member = {"server": declaration.server, "tool": tool.name}
        if tool.annotations and tool.annotations.read_only_hint:
            member["read_only"] = True
        operations[_tool_key(tool.name, operations.keys())] = {
            "title": tool.title or tool.name,
            "description": tool.description or tool.title or tool.name,
            "input_schema": tool.input_schema,
            "output_schema": tool.output_schema or {},
            "mcp": member,
            "tags": sorted({"mcp", declaration.server}),
            "effects": ["net:request"],
            "permissions": {"net_access": True},
            "execution": {
                "mode": "request",
                "timeout_ms": 300000,
                "cancellation": "unsupported",
                "on_revoke": "drain",
                "retry": "never",
            },
        }
    document = {
        **declaration.header,
        "schema_version": "1",
        "members": {"operations": operations, "skills": {}},
    }
    legacy = parse_definition(yaml.safe_dump(document), source=declaration.filename)
    document.update(
        schema_version="2", members=[member.to_wire() for member in legacy.to_members()]
    )
    text = yaml.safe_dump(document, sort_keys=True, allow_unicode=True)
    result = parse_definition(text, source=declaration.filename)
    (declaration.source / "ability.yaml").write_text(text, encoding="utf-8", newline="\n")
    return result
