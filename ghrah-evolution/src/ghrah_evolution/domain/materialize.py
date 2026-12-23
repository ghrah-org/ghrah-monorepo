"""只在内存中把已校验的文本修改应用到目标 SKILL.md；不执行被检内容。"""

from __future__ import annotations

import difflib
import hashlib
import re
from dataclasses import dataclass
from typing import Any

import yaml

from .models import TARGET_MEMBER

MARKER = "<!-- ghrah:evolution:guidance:v1 -->"
MAX_OUTPUT_OVERHEAD = 4096
_SKILL_NAME = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")


class MaterializeError(Exception):
    """候选文本违反目标、frontmatter、预算或重复规则。"""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True, slots=True)
class Materialized:
    """一次成功的候选补丁结果。"""

    text_bytes: bytes
    patched_sha256: str
    diff: str
    changed_paths: tuple[str, ...]
    warnings: tuple[str, ...] = ()


def _frontmatter(text: str) -> tuple[dict[str, Any], str, str]:
    lines = text.splitlines(keepends=True)
    if not lines or lines[0].rstrip("\r\n") != "---":
        raise MaterializeError("INVALID_FRONTMATTER", "目标缺少 YAML frontmatter")
    closing = next(
        (index for index in range(1, len(lines)) if lines[index].rstrip("\r\n") == "---"),
        None,
    )
    if closing is None:
        raise MaterializeError("INVALID_FRONTMATTER", "目标 frontmatter 未闭合")
    source = "".join(lines[1:closing]).replace("\r\n", "\n")
    try:
        data = yaml.safe_load(source)
    except yaml.YAMLError as exc:
        raise MaterializeError("INVALID_FRONTMATTER", "目标 frontmatter 不是合法 YAML") from exc
    if not isinstance(data, dict):
        raise MaterializeError("INVALID_FRONTMATTER", "目标 frontmatter 必须是映射")
    body = "".join(lines[closing + 1 :])
    return data, body, source


def _validate_target(data: dict[str, Any], member: str) -> None:
    matched = TARGET_MEMBER.fullmatch(member)
    directory = member.split("/")[1] if matched else ""
    name = data.get("name")
    description = data.get("description")
    if not isinstance(name, str) or not _SKILL_NAME.fullmatch(name) or name != directory:
        raise MaterializeError("INVALID_FRONTMATTER", "Skill name 必须与父目录一致")
    if not isinstance(description, str) or not description.strip() or len(description) > 1024:
        raise MaterializeError("INVALID_FRONTMATTER", "description 必须非空且不超过 1024 字符")


def _guidance_items(items: object) -> list[str]:
    if not isinstance(items, list) or not 1 <= len(items) <= 5:
        raise MaterializeError("INVALID_GUIDANCE", "guidance 必须包含 1..5 条")
    normalized: list[str] = []
    for item in items:
        if not isinstance(item, str) or "\n" in item or "\r" in item:
            raise MaterializeError("INVALID_GUIDANCE", "guidance 每项必须是单行文本")
        stripped = item.strip()
        if not stripped or len(stripped) > 200:
            raise MaterializeError("INVALID_GUIDANCE", "guidance 每项必须非空且不超过 200 字符")
        normalized.append(stripped)
    if sum(len(item) for item in normalized) > 1200:
        raise MaterializeError("INVALID_GUIDANCE", "guidance 合计不得超过 1200 字符")
    return normalized


def _existing_guidance(body: str) -> set[str]:
    existing: set[str] = set()
    lines = body.splitlines()
    for index, line in enumerate(lines):
        if line != MARKER:
            continue
        cursor = index + 1
        while cursor < len(lines) and lines[cursor] != "## 实践补充":
            cursor += 1
        cursor += 1
        while cursor < len(lines) and not lines[cursor].strip():
            cursor += 1
        while cursor < len(lines) and lines[cursor].startswith("- "):
            existing.add(lines[cursor][2:])
            cursor += 1
    return existing


def _dump_frontmatter(data: dict[str, Any]) -> str:
    dumped = yaml.safe_dump(
        data,
        allow_unicode=True,
        sort_keys=False,
        default_flow_style=False,
        width=4096,
    )
    return f"---\n{dumped}---\n"


def materialize(baseline: bytes, target_member: str, draft: dict[str, Any]) -> Materialized:
    """校验并应用 set_description/append_guidance，返回文本、摘要和展示 diff。"""
    if TARGET_MEMBER.fullmatch(target_member) is None:
        raise MaterializeError("INVALID_TARGET", "目标成员不是规范的 skills/<name>/SKILL.md")
    if set(draft) != {"changes"} or not isinstance(draft["changes"], list):
        raise MaterializeError("INVALID_PATCH", "草稿只允许 changes 数组")
    changes = draft["changes"]
    if not 1 <= len(changes) <= 2:
        raise MaterializeError("INVALID_PATCH", "草稿必须包含一至两个操作")
    try:
        baseline_text = baseline.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise MaterializeError("INVALID_TARGET", "目标不是合法 UTF-8") from exc
    if len(baseline) > 65536:
        raise MaterializeError("INVALID_TARGET", "目标超过 64 KiB 预算")
    data, original_body, _source = _frontmatter(baseline_text)
    _validate_target(data, target_member)
    operations: dict[str, Any] = {}
    for change in changes:
        if not isinstance(change, dict) or change.get("op") not in (
            "set_description",
            "append_guidance",
        ):
            raise MaterializeError("INVALID_PATCH", "只允许声明过的两个文本操作")
        operation = change["op"]
        if operation in operations:
            raise MaterializeError("INVALID_PATCH", "同一草稿不得重复操作")
        if set(change) != ({"op", "value"} if operation == "set_description" else {"op", "items"}):
            raise MaterializeError("INVALID_PATCH", "操作包含未知字段或缺失字段")
        operations[operation] = change
    final_data = dict(data)
    text = baseline_text
    if "set_description" in operations:
        value = operations["set_description"]["value"]
        if not isinstance(value, str) or len(value) > 1024 or not value.strip():
            raise MaterializeError("INVALID_DESCRIPTION", "description 必须非空且不超过 1024 字符")
        final_data["description"] = value.strip()
        _validate_target(final_data, target_member)
        text = _dump_frontmatter(final_data) + original_body
    if "append_guidance" in operations:
        items = _guidance_items(operations["append_guidance"]["items"])
        if "set_description" in operations:
            _updated, body, _updated_source = _frontmatter(text)
        else:
            body = original_body
        existing = _existing_guidance(body)
        fresh = [item for item in dict.fromkeys(items) if item not in existing]
        if not fresh:
            raise MaterializeError("DUPLICATE_GUIDANCE", "所有 guidance 已存在于目标中")
        normalized_body = body.rstrip("\r\n") + "\n"
        bullets = "\n".join(f"- {item}" for item in fresh)
        block = f"{MARKER}\n## 实践补充\n\n{bullets}\n"
        prefix = (
            _dump_frontmatter(final_data)
            if "set_description" in operations
            else baseline_text[: len(baseline_text) - len(original_body)]
        )
        text = prefix + normalized_body + "\n" + block
    output = text.encode("utf-8")
    if len(output) > len(baseline) + MAX_OUTPUT_OVERHEAD:
        raise MaterializeError("PATCH_TOO_LARGE", "候选正文超过基线加 4096 字节预算")
    if output == baseline:
        raise MaterializeError("NO_CHANGE", "候选没有产生任何文本变化")
    diff = "".join(
        difflib.unified_diff(
            baseline_text.splitlines(keepends=True),
            text.splitlines(keepends=True),
            fromfile=f"a/{target_member}",
            tofile=f"b/{target_member}",
            n=3,
        )
    )
    return Materialized(output, hashlib.sha256(output).hexdigest(), diff, (target_member,))
