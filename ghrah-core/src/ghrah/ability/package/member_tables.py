# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""把两代 Ability wire 的成员形状归一为运行时成员表。"""

from collections.abc import Mapping
from typing import Any

from .errors import ManifestValidationError
from .member import Member, MemberError
from .schema_fields import (
    _OPERATION_KEY_PATTERN,
    _SKILL_KEY_PATTERN,
    DEFAULT_EXECUTION,
    EMPTY_SCHEMA,
    SKILL_BODY_DIR,
    SKILL_FILE_NAME,
    SUPPORTED_SCHEMA_VERSIONS,
)

_V1_TOP_LEVEL_KEYS = frozenset(
    {"format", "schema_version", "origin", "identity", "title", "description", "mcp", "members"}
)

_V1_OPERATION_KEYS = frozenset(
    {
        "title",
        "description",
        "entry",
        "mcp",
        "input_schema",
        "output_schema",
        "effects",
        "resources",
        "execution",
        "expose",
        "tags",
        "permissions",
    }
)
_V1_SKILL_KEYS = frozenset(
    {"title", "description", "tags", "body", "assets", "references", "scripts"}
)


def _require_object_schema(where: str, schema: Any) -> dict[str, Any]:
    """校验 Operation 的 in/out schema 是对象形状的 JSON Schema。

    Args:
        where: 报错前缀（``members.operations.<键>.input_schema`` 之类）。
        schema: 待校验的值。

    Returns:
        原样返回校验通过的 schema 映射。

    Raises:
        ManifestValidationError: 不是映射、类型不是 ``object``，或未关闭
            ``additionalProperties``。
    """
    if not isinstance(schema, dict):
        raise ManifestValidationError(f"{where} 必须是映射")
    if schema.get("type") != "object":
        raise ManifestValidationError(f"{where} 必须是 type: object")
    if schema.get("additionalProperties") is not False:
        raise ManifestValidationError(f"{where} 必须显式 additionalProperties: false")
    return schema


def _member_relative_path(member: Member, source: str) -> str:
    """把成员的 ``data.path`` 剥成包内相对路径（v1 索引的 ``entry`` / ``body.path``）。"""
    try:
        return member.package_relative_path()
    except MemberError as exc:
        raise ManifestValidationError(f"{source}: {exc}") from exc


def _normalize_member(item: Any, source: str) -> Member:
    """在包解析边界丢弃旧可见与绑定字段，并归一 MCP Operation。"""
    if isinstance(item, Mapping):
        item = dict(item)
        axes = item.pop("axes", None)
        if axes is not None and (
            not isinstance(axes, Mapping) or set(axes) - {"visible", "bind", "available"}
        ):
            raise MemberError(f"{source}: 旧 axes 含无效字段")
        if item.get("type") == "mcp" and isinstance(item.get("data"), Mapping):
            data = dict(item["data"])
            if "mcp" in data:
                raise MemberError(f"{source}: 旧 MCP 成员重复声明执行来源")
            data["mcp"] = {
                key: data.pop(key) for key in ("server", "tool", "read_only") if key in data
            }
            item.update(type="operation", data=data)
    return Member.from_wire(item, source=source)


def _members_list_to_tables(items: list[Any], identity: Any, source: str) -> dict[str, Any]:
    """把 v2 的成员记录列表还原成 v1 的两段映射。

    只做一次结构适配：之后的字段级校验（schema 形状、entry 约定、body 约定）
    全部沿用两段式那一套，避免"成员列表"与"两段映射"各自长出第二套规则。

    Args:
        items: ``members`` 列表原文。
        identity: 顶层的 ``identity`` 映射（用于核对包身份与版本）。
        source: 报错前缀。

    Returns:
        ``{"operations": {...}, "skills": {...}}``，形状与 v1 索引一致。

    Raises:
        ManifestValidationError: 成员记录非法、与头段身份不一致，或路径不在包前缀下。
    """
    if not isinstance(identity, Mapping):
        raise ManifestValidationError(f"{source}: 成员列表要求 identity 是映射")
    namespace = identity.get("namespace")
    version = identity.get("version")
    name = identity.get("name") or namespace
    operations: dict[str, Any] = {}
    skills: dict[str, Any] = {}
    seen: set[str] = set()
    for index, item in enumerate(items):
        try:
            member = _normalize_member(item, f"{source}.members[{index}]")
        except MemberError as exc:
            raise ManifestValidationError(str(exc)) from exc
        if member.key in seen:
            raise ManifestValidationError(f"{source}: 成员重复 {member.member!r}")
        seen.add(member.key)
        if member.namespace != namespace or member.name != name:
            raise ManifestValidationError(
                f"{source}: 成员 {member.member!r} 的包身份与头段 identity 不一致"
                f"（{member.namespace}.{member.name} != {namespace}.{name}）"
            )
        if member.ability_type == "external" and member.version != version:
            raise ManifestValidationError(
                f"{source}: 成员 {member.member!r} 的 version {member.version!r} "
                f"与头段 identity.version {version!r} 不一致"
            )
        if member.ability_type == "kernel" and namespace != "ghrah":
            raise ManifestValidationError(
                f"{source}: ability_type=kernel 只用于内置件（namespace 必须是 ghrah）"
            )
        data = dict(member.data)
        key = member.key
        if member.type == "skill":
            skills[key] = {
                "title": data["title"],
                "description": data["description"],
                "tags": data.get("tags") or [],
                "body": {
                    "path": _member_relative_path(member, source),
                    "media_type": data["media_type"],
                },
                "assets": data.get("assets") or {},
                "references": data.get("references") or {},
                "scripts": data.get("scripts") or {},
            }
            continue
        if "expose" in data and not isinstance(data["expose"], bool):
            raise ManifestValidationError(f"{source}: 成员 {key} 的 expose 必须为布尔值")
        operation: dict[str, Any] = {
            "title": data["title"],
            "description": data["description"],
            "input_schema": data["input_schema"],
            "output_schema": data["output_schema"],
            "effects": data.get("effects") or [],
            "resources": data.get("resources") or {},
            "execution": data.get("execution") or dict(DEFAULT_EXECUTION),
            "expose": data.get("expose", True),
            "tags": data.get("tags") or [],
            "permissions": data.get("permissions") or {},
        }
        if "mcp" in data:
            operation["mcp"] = data["mcp"]
        else:
            operation["entry"] = _member_relative_path(member, source)
        operations[key] = operation
    return {"operations": operations, "skills": skills}


def _from_members(data: dict[str, Any], source: str) -> dict[str, Any]:
    """把 v1 的 ``members`` 两段式展开成运行时成员表。

    只做一次结构适配：v1 索引写 ``entry``（实现文件）与成员契约；运行期沿用
    ``operations`` / ``skills`` 两张表，并把 ``entry`` 归一成 ``script`` 内容资源。
    旧格式 ``0.1-draft`` / ``0.2`` 在这里明确拒绝——不读、不猜、不迁移。

    Args:
        data: YAML 解析出的顶层映射（含 ``members``）。
        source: 报错时用的来源标签。

    Returns:
        运行时形状的映射（``operations`` / ``skills`` 顶层表）。

    Raises:
        ManifestValidationError: 不是 v1、缺 ``members``、成员形状非法、
            未知字段或 ``entry`` 不等于 ``operations/<键>.py``。
    """
    version = data.get("schema_version")
    if not isinstance(version, str) or version not in SUPPORTED_SCHEMA_VERSIONS:
        raise ManifestValidationError(
            f"{source}: 只支持 schema_version '1'（两段式）或 '2'（成员记录列表），"
            f"当前是 {version!r}；旧格式 0.1-draft / 0.2 已退役，不提供迁移旁路"
        )
    unknown_top = set(data) - _V1_TOP_LEVEL_KEYS
    if unknown_top:
        raise ManifestValidationError(
            f"{source}: 顶层未知字段 {sorted(unknown_top)}（契约拒绝未知字段）"
        )
    if "members" not in data:
        raise ManifestValidationError(f"{source}: 定义缺少 members")
    members = data.get("members")
    if isinstance(members, list):
        members = _members_list_to_tables(members, data.get("identity"), source)
    if not isinstance(members, dict):
        raise ManifestValidationError(f"{source}: members 必须是列表或映射")
    unknown_members = set(members) - {"operations", "skills"}
    if unknown_members:
        raise ManifestValidationError(
            f"{source}: members 未知字段 {sorted(unknown_members)}（只允许 operations / skills）"
        )
    raw_operations = members.get("operations") or {}
    raw_skills = members.get("skills") or {}
    if not isinstance(raw_operations, dict):
        raise ManifestValidationError(f"{source}: members.operations 必须是映射")
    if not isinstance(raw_skills, dict):
        raise ManifestValidationError(f"{source}: members.skills 必须是映射")
    if not raw_operations and not raw_skills:
        raise ManifestValidationError(f"{source}: 包必须至少有一个成员（Operation 或 Skill）")

    operations: dict[str, Any] = {}
    for key, raw in raw_operations.items():
        if not isinstance(key, str) or not _OPERATION_KEY_PATTERN.fullmatch(key):
            raise ManifestValidationError(f"{source}: 非法 Operation 键 {key!r}")
        if not isinstance(raw, dict):
            raise ManifestValidationError(f"{source}: members.operations.{key} 必须是映射")
        unknown = set(raw) - _V1_OPERATION_KEYS
        if unknown:
            raise ManifestValidationError(
                f"{source}: members.operations.{key} 未知字段 {sorted(unknown)}（契约拒绝未知字段）"
            )
        is_mcp = data.get("origin") == "mcp"
        missing = {"title", "description", "mcp" if is_mcp else "entry"} - set(raw)
        if missing:
            raise ManifestValidationError(
                f"{source}: members.operations.{key} 缺少必填字段 {sorted(missing)}"
            )
        entry = raw.get("entry")
        expected_entry = f"operations/{key}.py"
        if is_mcp and "entry" in raw:
            raise ManifestValidationError(f"{source}: MCP 成员不得声明 entry")
        if not is_mcp and "mcp" in raw:
            raise ManifestValidationError(f"{source}: source 成员不得声明 mcp")
        if not is_mcp and entry != expected_entry:
            raise ManifestValidationError(
                f"{source}: members.operations.{key}.entry 必须是 "
                f"{expected_entry!r}，当前是 {entry!r}"
            )
        input_schema = raw.get("input_schema") or dict(EMPTY_SCHEMA)
        output_schema = raw.get("output_schema") or dict(EMPTY_SCHEMA)
        if not is_mcp:
            _require_object_schema(f"{source}: members.operations.{key}.input_schema", input_schema)
            _require_object_schema(
                f"{source}: members.operations.{key}.output_schema", output_schema
            )
        else:
            input_schema = raw.get("input_schema", {})
            output_schema = raw.get("output_schema", {})
            if not isinstance(input_schema, dict) or not isinstance(output_schema, dict):
                raise ManifestValidationError(f"{source}: MCP schema 必须是对象")
        operations[key] = {
            "title": raw["title"],
            "description": raw["description"],
            "input_schema": input_schema,
            "output_schema": output_schema,
            "effects": raw.get("effects") or [],
            "resources": raw.get("resources") or {},
            "execution": raw.get("execution") or dict(DEFAULT_EXECUTION),
            "entry": None if is_mcp else {"path": entry, "media_type": "text/x-python"},
            "mcp": raw.get("mcp"),
            "expose": raw.get("expose", True),
            "tags": raw.get("tags") or [],
            "permissions": raw.get("permissions") or {},
        }

    skills: dict[str, Any] = {}
    for key, raw in raw_skills.items():
        if not isinstance(key, str) or not _SKILL_KEY_PATTERN.fullmatch(key):
            raise ManifestValidationError(f"{source}: 非法 Skill 键 {key!r}")
        if not isinstance(raw, dict):
            raise ManifestValidationError(f"{source}: members.skills.{key} 必须是映射")
        unknown = set(raw) - _V1_SKILL_KEYS
        if unknown:
            raise ManifestValidationError(
                f"{source}: members.skills.{key} 未知字段 {sorted(unknown)}（契约拒绝未知字段）"
            )
        missing = {"title", "description", "body"} - set(raw)
        if missing:
            raise ManifestValidationError(
                f"{source}: members.skills.{key} 缺少必填字段 {sorted(missing)}"
            )
        body = raw["body"]
        if not isinstance(body, dict):
            raise ManifestValidationError(f"{source}: members.skills.{key} 缺少 body")
        expected_body = f"{SKILL_BODY_DIR}/{key}/{SKILL_FILE_NAME}"
        if body.get("path") != expected_body:
            raise ManifestValidationError(
                f"{source}: members.skills.{key}.body.path 必须是 {expected_body!r}，"
                f"当前是 {body.get('path')!r}"
            )
        skills[key] = {
            "title": raw.get("title") or key,
            "description": raw.get("description") or "",
            "body": body,
            "tags": raw.get("tags") or [],
            "assets": raw.get("assets") or {},
            "references": raw.get("references") or {},
            "scripts": raw.get("scripts") or {},
        }

    normalized = {key: value for key, value in data.items() if key != "members"}
    normalized["operations"] = operations
    normalized["skills"] = skills
    return normalized
