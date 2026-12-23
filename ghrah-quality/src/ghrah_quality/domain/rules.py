"""只读快照上的确定性规则 K001–K008。"""

from __future__ import annotations

import hashlib
import posixpath
import re
from dataclasses import dataclass

from .models import Finding, SnapshotEntry, SnapshotView
from .policies import Policy
from .strict_yaml import load_mapping

SKILL_PATH = re.compile(r"^skills/([^/]+)/SKILL\.md$")
SKILL_NAME = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})")
INLINE_LINK = re.compile(r"(?<!!)\[([^\]\n]+)\]\(([^)\n]+)\)")
REFERENCE_DEF = re.compile(r"^ {0,3}\[([^\]\n]+)\]:[ \t]*(.*)$")
SCHEME = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:")
BACKTICKS = re.compile(r"`+")
MAX_DESCRIPTION_CODEPOINTS = 1024
MIN_DESCRIPTION_CHARS = 40
MAX_BODY_CODEPOINTS = 12000


@dataclass(frozen=True, slots=True)
class RawFinding:
    """规则产生的、尚未分配展示 ID 的发现。"""

    code: str
    severity: str
    member: str
    explanation: str
    location: str
    line: int | None = None
    excerpt: str | None = None
    suggestion: str | None = None


@dataclass(frozen=True, slots=True)
class DeterministicOutcome:
    """确定性阶段的可报告结果，不含任何模型结论。"""

    members: tuple[dict[str, object], ...]
    errors: tuple[Finding, ...]
    warnings: tuple[Finding, ...]
    evaluated_members: tuple[str, ...]
    not_evaluated_members: tuple[dict[str, str], ...]
    outside_scope_member_count: int
    complete_for_scope: bool
    member_limit_exceeded: bool


@dataclass(frozen=True, slots=True)
class _CheckedMember:
    record: dict[str, object]
    findings: tuple[RawFinding, ...]


def _finding_id(inspection_id: str, item: RawFinding) -> str:
    material = f"{inspection_id}:{item.code}:{item.member}:{item.location}"
    return hashlib.sha256(material.encode("utf-8")).hexdigest()[:16]


def _materialize(inspection_id: str, item: RawFinding) -> Finding:
    return Finding(
        id=_finding_id(inspection_id, item),
        source="deterministic",
        code=item.code,
        severity=item.severity,
        member=item.member,
        explanation=item.explanation,
        line=item.line,
        excerpt=item.excerpt,
        suggestion=item.suggestion,
    )


def _strip_inline_code(line: str) -> str:
    result: list[str] = []
    position = 0
    while position < len(line):
        match = BACKTICKS.search(line, position)
        if match is None:
            result.append(line[position:])
            break
        result.append(line[position : match.start()])
        marker = match.group(0)
        closing = line.find(marker, match.end())
        if closing == -1:
            result.append(marker)
            position = match.end()
            continue
        result.append(" " * (closing + len(marker) - match.start()))
        position = closing + len(marker)
    return "".join(result)


def _destination(raw: str) -> str | None:
    value = raw.strip()
    if not value:
        return None
    if value.startswith("<"):
        end = value.find(">")
        return value[1:end].strip() if end > 0 else None
    return value.split(None, 1)[0]


def _broken_reference(destination: str, member: str, snapshot_paths: frozenset[str]) -> str | None:
    if not destination or destination.startswith("#"):
        return None
    if destination.startswith("//") or SCHEME.match(destination):
        return None
    path = re.split(r"[#?]", destination, maxsplit=1)[0]
    if not path:
        return None
    skill_dir = posixpath.dirname(member)
    normalized = posixpath.normpath(posixpath.join(skill_dir, path))
    if not normalized.startswith(skill_dir + "/"):
        return "引用越出所属 Skill 目录"
    if normalized not in snapshot_paths:
        return "引用目标不在快照文件索引中"
    return None


def _markdown_links(body: str) -> list[tuple[int, str, str]]:
    links: list[tuple[int, str, str]] = []
    fence: tuple[str, int] | None = None
    for line_number, raw_line in enumerate(body.splitlines(), start=1):
        line = raw_line.rstrip("\r\n")
        fence_match = FENCE.match(line)
        if fence is not None:
            if fence_match is not None:
                marker = fence_match.group(1)
                rest = line[fence_match.end() :].strip()
                if marker[0] == fence[0] and len(marker) >= fence[1] and not rest:
                    fence = None
            continue
        if fence_match is not None:
            marker = fence_match.group(1)
            fence = (marker[0], len(marker))
            continue
        cleaned = _strip_inline_code(line)
        for match in INLINE_LINK.finditer(cleaned):
            destination = _destination(match.group(2))
            if destination is not None:
                links.append((line_number, "inline", destination))
        reference = REFERENCE_DEF.match(cleaned)
        if reference is not None and not reference.group(1).startswith("^"):
            destination = _destination(reference.group(2))
            if destination is not None:
                links.append((line_number, "reference", destination))
    return links


def _has_substantive_body(body: str) -> bool:
    """判断正文除空白、标题与 Markdown 分隔线外是否仍有内容。"""
    structural = re.compile(r"^ {0,3}(?:#{1,6}(?:[ \t]+.*)?|=+|-+|\*+|_+)[ \t]*$")
    return any(line.strip() and not structural.fullmatch(line) for line in body.splitlines())


def _check_member(entry: SnapshotEntry, snapshot_paths: frozenset[str]) -> _CheckedMember:
    member = entry.path
    directory = SKILL_PATH.fullmatch(member)
    directory_name = directory.group(1) if directory is not None else ""
    base_record: dict[str, object] = {
        "member": member,
        "name": None,
        "status": "checked",
        "description_codepoints": None,
        "body_codepoints": None,
    }
    try:
        text = entry.data.decode("utf-8")
    except UnicodeDecodeError:
        return _CheckedMember(
            base_record,
            (
                RawFinding(
                    "K001",
                    "error",
                    member,
                    "文件不是合法的 UTF-8 文本。",
                    "K001",
                ),
            ),
        )
    if "\x00" in text:
        return _CheckedMember(
            base_record,
            (RawFinding("K001", "error", member, "文件包含 NUL 字符。", "K001"),),
        )

    lines = text.splitlines(keepends=True)
    first_is_opening = bool(lines) and lines[0].rstrip("\r\n") == "---"
    closing_index: int | None = None
    if first_is_opening:
        for index in range(1, len(lines)):
            if lines[index].rstrip("\r\n") == "---":
                closing_index = index
                break
    if first_is_opening and closing_index is None:
        return _CheckedMember(
            base_record,
            (RawFinding("K002", "error", member, "frontmatter 缺少结束分隔行。", "K002"),),
        )

    findings: list[RawFinding] = []
    if not first_is_opening:
        findings.append(RawFinding("K003", "error", member, "缺少合法的 name。", "K003"))
        findings.append(RawFinding("K004", "error", member, "缺少合法的 description。", "K004"))
        if text.strip():
            return _CheckedMember(base_record, tuple(findings))
        findings.append(RawFinding("K005", "error", member, "Skill 正文为空。", "K005"))
        return _CheckedMember(base_record, tuple(findings))

    assert closing_index is not None
    header_text = "".join(lines[1:closing_index])
    data = load_mapping(header_text)
    if data is None:
        return _CheckedMember(
            base_record,
            (
                RawFinding(
                    "K002",
                    "error",
                    member,
                    "frontmatter 不是合法且无重复键的 YAML 映射。",
                    "K002",
                ),
            ),
        )
    body = "".join(lines[closing_index + 1 :])
    record = {
        **base_record,
        "body_codepoints": len(body),
    }

    name = data.get("name")
    valid_name = isinstance(name, str) and SKILL_NAME.fullmatch(name) is not None
    if not isinstance(name, str):
        findings.append(RawFinding("K003", "error", member, "name 缺失或不是字符串。", "K003"))
    elif not valid_name:
        findings.append(
            RawFinding(
                "K003",
                "error",
                member,
                "name 不符合小写字母、数字和连字符组成的格式。",
                "K003",
            )
        )
    elif name != directory_name:
        findings.append(
            RawFinding(
                "K003",
                "error",
                member,
                f"name “{name}”与父目录名 “{directory_name}”不一致。",
                "K003",
                suggestion="将 name 改为父目录名，或同步重命名目录后重新提交。",
            )
        )
    if valid_name and name == directory_name:
        record["name"] = name

    description = data.get("description")
    trimmed_description = description.strip() if isinstance(description, str) else None
    description_codepoints = len(trimmed_description) if trimmed_description is not None else None
    record["description_codepoints"] = description_codepoints
    description_valid = (
        isinstance(description, str)
        and bool(trimmed_description)
        and len(trimmed_description) <= MAX_DESCRIPTION_CODEPOINTS
    )
    if not isinstance(description, str):
        findings.append(
            RawFinding("K004", "error", member, "description 缺失或不是字符串。", "K004")
        )
    elif description_codepoints == 0:
        findings.append(
            RawFinding("K004", "error", member, "description 去掉首尾空白后为空。", "K004")
        )
    elif description_codepoints is not None and description_codepoints > MAX_DESCRIPTION_CODEPOINTS:
        findings.append(
            RawFinding(
                "K004",
                "error",
                member,
                f"description 超过 {MAX_DESCRIPTION_CODEPOINTS} 个 Unicode 码点。",
                "K004",
            )
        )

    if not _has_substantive_body(body):
        findings.append(
            RawFinding("K005", "error", member, "Skill 正文为空或仅有空白与标题。", "K005")
        )

    if description_valid and trimmed_description is not None:
        substantive = sum(not char.isspace() for char in trimmed_description)
        if substantive < MIN_DESCRIPTION_CHARS:
            findings.append(
                RawFinding(
                    "K006",
                    "warn",
                    member,
                    f"description 仅有 {substantive} 个非空白字符，少于 {MIN_DESCRIPTION_CHARS}。",
                    "K006",
                )
            )

    for line_number, kind, destination in _markdown_links(body):
        problem = _broken_reference(destination, member, snapshot_paths)
        if problem is not None:
            findings.append(
                RawFinding(
                    "K007",
                    "error",
                    member,
                    f"{kind} 引用“{destination}”无效：{problem}。",
                    f"{line_number}:{destination}",
                    line=line_number,
                    excerpt=destination,
                    suggestion="改为快照内此 Skill 目录下的有效相对路径，或移除该引用。",
                )
            )

    if len(body) > MAX_BODY_CODEPOINTS:
        findings.append(
            RawFinding(
                "K008",
                "warn",
                member,
                f"正文共 {len(body)} 个 Unicode 码点，超过 {MAX_BODY_CODEPOINTS}。",
                "K008",
            )
        )
    return _CheckedMember(record, tuple(findings))


def evaluate_deterministic(
    inspection_id: str, snapshot: SnapshotView, policy: Policy
) -> DeterministicOutcome:
    """按固定路径顺序检查至多 max_skill_members 个 Skill 文本成员。"""
    entries = sorted(snapshot.entries, key=lambda entry: entry.path.encode("utf-8"))
    skill_entries = [entry for entry in entries if SKILL_PATH.fullmatch(entry.path)]
    limit = policy.limits["max_skill_members"]
    selected = skill_entries[:limit]
    member_limit_exceeded = len(skill_entries) > limit
    snapshot_paths = frozenset(entry.path for entry in entries)

    records: list[dict[str, object]] = []
    errors: list[Finding] = []
    warnings: list[Finding] = []
    evaluated: list[str] = []
    skipped: list[dict[str, str]] = []
    for entry in selected:
        if len(entry.data) > policy.limits["max_member_bytes"]:
            skipped.append({"member": entry.path, "reason": "MEMBER_TOO_LARGE"})
            continue
        checked = _check_member(entry, snapshot_paths)
        records.append(checked.record)
        evaluated.append(entry.path)
        for raw in checked.findings:
            materialized = _materialize(inspection_id, raw)
            if raw.severity == "error":
                errors.append(materialized)
            else:
                warnings.append(materialized)

    outside_count = len(entries) - len(skill_entries) + max(0, len(skill_entries) - limit)
    complete = bool(evaluated) and not skipped and not member_limit_exceeded
    return DeterministicOutcome(
        members=tuple(records),
        errors=tuple(errors),
        warnings=tuple(warnings),
        evaluated_members=tuple(evaluated),
        not_evaluated_members=tuple(skipped),
        outside_scope_member_count=outside_count,
        complete_for_scope=complete,
        member_limit_exceeded=member_limit_exceeded,
    )
