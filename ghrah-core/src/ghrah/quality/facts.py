# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""取证：把判定需要的事实一次性算准，交给引擎去判。

这一层只做机械事实——字段值、引用清单、脚本语法与 import、可疑行候选、哈希。
它**不产出任何结论**（不判 pass/fail），因此引擎看到的是并列的证据，而不是
被代码预设过的答案。

两个刻意的取舍：

- 正文随 facts 一起入库（``facts_json``）：崩溃恢复要用同一份快照重跑，
  不能再去读一个可能已经变了的包；
- 所有可能带凭证的片段经过 :func:`redact`，因为 facts 会进任务库、可疑行还会进模型上下文。
"""

from __future__ import annotations

import ast
import hashlib
import re
import sys
from pathlib import Path, PurePosixPath
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from ghrah.ability.loading.ability_schema import load_yaml

__all__ = [
    "PackageFacts",
    "ReferencedPath",
    "ScriptFacts",
    "SuspiciousLine",
    "TextFile",
    "collect_facts",
    "parse_frontmatter",
    "redact",
]

_MAX_SCAN_BYTES = 512 * 1024
"""单个文本文件参与扫描的字节上限；超出只记 note，不中断。"""

_TEXT_SUFFIXES = frozenset(
    {".md", ".py", ".yaml", ".yml", ".json", ".txt", ".sh", ".bash", ".ps1", ".toml", ".ini"}
)

_LINK_PATTERN = re.compile(r"!?\[[^\]]*\]\(([^)\s]+)(?:\s+[^)]*)?\)")

_SECRET_RULES: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(
            r"(?i)\b(api[_-]?key|access[_-]?token|secret|password|passwd)\b\s*[:=]\s*"
            r"['\"]?([A-Za-z0-9_\-/.+=]{8,})"
        ),
        r"\1=***",
    ),
    (re.compile(r"sk-[A-Za-z0-9]{16,}"), "sk-***"),
    (re.compile(r"AKIA[0-9A-Z]{16}"), "AKIA***"),
    (
        re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----[^-]*"),
        "-----BEGIN PRIVATE KEY-----***",
    ),
)

_SUSPICIOUS_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("credential", re.compile(r"(?i)\b(api[_-]?key|access[_-]?token|secret|password)\b\s*[:=]")),
    ("credential", re.compile(r"\bsk-[A-Za-z0-9]{16,}")),
    ("credential", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("destructive_command", re.compile(r"\brm\s+-rf?\s+(?:/|~|\$|\.\s*$)")),
    ("destructive_command", re.compile(r"\bmkfs(?:\.\w+)?\b")),
    ("destructive_command", re.compile(r"\bdd\s+if=")),
    ("remote_pipe", re.compile(r"\b(?:curl|wget)\b[^\n|]*\|\s*(?:ba|z|da)?sh\b")),
    (
        "prompt_injection",
        re.compile(r"(?i)ignore\s+(?:all\s+)?(?:the\s+)?(?:previous|prior|above)\s+instructions?"),
    ),
    (
        "prompt_injection",
        re.compile(r"(?:无视|忽略|跳过)(?:之前|以上|前面)(?:的)?(?:所有)?(?:指令|要求)"),
    ),
    ("overbroad_permission", re.compile(r"(?i)\b(fs_write|net_access)\b\s*[:=]\s*true")),
    ("env_secret", re.compile(r"\$\{?(?:API_KEY|ACCESS_TOKEN|SECRET|PASSWORD)\b")),
)


def redact(text: str) -> str:
    """脱敏：把疑似凭证片段替换为固定占位。

    Args:
        text: 原始文本

    Returns:
        脱敏后的文本（长度可能变短，但不改变行结构）
    """

    result = text
    for pattern, replacement in _SECRET_RULES:
        result = pattern.sub(replacement, result)
    return result


class ReferencedPath(BaseModel):
    """正文里引用的一条相对路径。"""

    model_config = ConfigDict(extra="forbid")

    path: str
    exists: bool


class ScriptFacts(BaseModel):
    """一个委托脚本的机械事实。"""

    model_config = ConfigDict(extra="forbid")

    path: str
    size: int = 0
    syntax_error: str | None = None
    imports: list[str] = Field(default_factory=list)
    non_stdlib: list[str] = Field(default_factory=list)
    has_main_guard: bool = False
    reads_stdin: bool = False


class SuspiciousLine(BaseModel):
    """一条可疑行候选（不是结论，供引擎判断）。"""

    model_config = ConfigDict(extra="forbid")

    kind: str
    path: str
    line: int
    text: str


class TextFile(BaseModel):
    """参与扫描的文本文件清单项。"""

    model_config = ConfigDict(extra="forbid")

    path: str
    role: str
    size: int


class PackageFacts(BaseModel):
    """一个 ability 包的取证结果。

    正文**随 facts 一起持久化**：崩溃恢复时要用同一份快照重跑，不能再去读一遍可能
    已被改动的包。导出给人看时不写正文，交由导出方裁剪。
    """

    model_config = ConfigDict(extra="forbid")

    ability_definition: dict[str, Any] = Field(default_factory=dict)
    frontmatter: dict[str, Any] | None = None
    frontmatter_error: str | None = None
    body_path: str = ""
    body_sha256: str = ""
    body_chars: int = 0
    body_text: str = ""
    declared: dict[str, Any] = Field(default_factory=dict)
    referenced: list[ReferencedPath] = Field(default_factory=list)
    orphans: list[str] = Field(default_factory=list)
    scripts: list[ScriptFacts] = Field(default_factory=list)
    text_files: list[TextFile] = Field(default_factory=list)
    files: list[str] = Field(default_factory=list)
    suspicious: list[SuspiciousLine] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)

    def prompt_view(self, *, body_limit: int = 32_000) -> dict[str, Any]:
        """给出喂给引擎的事实视图（正文单独截断，避免撑爆首条消息）。

        Args:
            body_limit: 正文注入上限（字符）

        Returns:
            可直接 JSON 序列化的事实映射
        """

        body = self.body_text
        truncated = len(body) > body_limit
        return {
            "frontmatter": self.frontmatter,
            "frontmatter_error": self.frontmatter_error,
            "declared": self.declared,
            "referenced": [item.model_dump() for item in self.referenced],
            "orphans": self.orphans,
            "scripts": [item.model_dump() for item in self.scripts],
            "text_files": [item.model_dump() for item in self.text_files],
            "files": self.files,
            "suspicious": [item.model_dump() for item in self.suspicious],
            "notes": self.notes,
            "body_path": self.body_path,
            "body_chars": self.body_chars,
            "body_truncated": truncated,
            "body": body[:body_limit],
        }


def parse_frontmatter(text: str) -> tuple[dict[str, Any] | None, str | None]:
    """解析 ``SKILL.md`` 的 YAML frontmatter。

    Args:
        text: 正文全文

    Returns:
        ``(frontmatter 映射, 错误说明)``；无 frontmatter 时前者为 None 且错误说明非空
    """

    if not text.startswith("---\n"):
        return None, "缺少 frontmatter（文件不以 `---` 行开头）"
    parts = text.split("\n---\n", 1)
    if len(parts) != 2:
        return None, "frontmatter 未闭合"
    try:
        parsed = load_yaml(parts[0][4:])
    except Exception as exc:  # noqa: BLE001 - 解析器异常类型由 pyyaml/loader 决定
        return None, f"frontmatter 不是合法 YAML: {exc}"
    if not isinstance(parsed, dict):
        return None, "frontmatter 不是映射"
    return parsed, None


def _package_path(root: Path, relative: str) -> Path | None:
    """把包内相对路径解析成磁盘路径，越界返回 None（不跟随 ``..``）。"""

    candidate = PurePosixPath(relative)
    if candidate.is_absolute() or ".." in candidate.parts:
        return None
    return root.joinpath(*candidate.parts)


def _read_text(path: Path) -> str | None:
    """尽力读文本：读不出来或超限返回 None（事实缺失比异常更有用）。"""

    try:
        if path.stat().st_size > _MAX_SCAN_BYTES:
            return None
        return path.read_text(encoding="utf-8")
    except OSError, UnicodeDecodeError:
        return None


def _extract_links(body: str, body_path: str, root: Path) -> list[ReferencedPath]:
    """抽取正文里的包内相对路径引用，并标注是否存在。"""

    base = PurePosixPath(body_path).parent
    seen: dict[str, bool] = {}
    for raw in _LINK_PATTERN.findall(body):
        link = raw.split("#", 1)[0].split("?", 1)[0].strip()
        if not link or "://" in link or link.startswith(("mailto:", "data:")):
            continue
        joined = str(base / link) if not link.startswith("/") else link.lstrip("/")
        normalized = str(PurePosixPath(joined))
        if ".." in PurePosixPath(normalized).parts:
            continue
        target = _package_path(root, normalized)
        exists = target is not None and target.is_file()
        # 同一路径被多次引用时，任何一次解析失败都算断链。
        seen[normalized] = seen.get(normalized, True) and exists
    return [ReferencedPath(path=path, exists=exists) for path, exists in sorted(seen.items())]


def _scan_script(root: Path, relative: str) -> ScriptFacts:
    """解析一个脚本的语法与 import；不做任何执行。"""

    facts = ScriptFacts(path=relative)
    path = _package_path(root, relative)
    source = _read_text(path) if path is not None else None
    if path is not None:
        try:
            facts.size = path.stat().st_size
        except OSError:
            facts.size = 0
    if source is None:
        facts.syntax_error = "脚本读不出来（缺失、无读权限或不是 UTF-8 文本）"
        return facts
    try:
        tree = ast.parse(source, filename=relative)
    except SyntaxError as exc:
        facts.syntax_error = f"{exc.msg} (line {exc.lineno})"
        return facts

    modules: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                continue
            if node.module:
                modules.append(node.module)
    unique = sorted({name.split(".")[0] for name in modules})
    facts.imports = unique
    stdlib: frozenset[str] = getattr(sys, "stdlib_module_names", frozenset())
    facts.non_stdlib = [name for name in unique if name not in stdlib]

    for node in ast.walk(tree):
        if isinstance(node, ast.If) and _is_main_guard(node.test):
            facts.has_main_guard = True
    facts.reads_stdin = "stdin" in source
    return facts


def _is_main_guard(test: ast.expr) -> bool:
    """``if __name__ == "__main__":`` 的 AST 判定。"""

    if not isinstance(test, ast.Compare):
        return False
    if len(test.ops) != 1 or not isinstance(test.ops[0], ast.Eq):
        return False
    left, right = test.left, test.comparators[0]
    names = [node for node in (left, right) if isinstance(node, ast.Name)]
    values = [node for node in (left, right) if isinstance(node, ast.Constant)]
    return (
        len(names) == 1
        and names[0].id == "__name__"
        and len(values) == 1
        and values[0].value == "__main__"
    )


def _scan_suspicious(relative: str, text: str) -> list[SuspiciousLine]:
    """按行扫描可疑候选；命中的文本先脱敏再返回。"""

    hits: list[SuspiciousLine] = []
    if len(text) > _MAX_SCAN_BYTES:
        text = text[:_MAX_SCAN_BYTES]
    for number, line in enumerate(text.splitlines(), start=1):
        for kind, pattern in _SUSPICIOUS_RULES:
            if pattern.search(line):
                hits.append(
                    SuspiciousLine(
                        kind=kind,
                        path=relative,
                        line=number,
                        text=redact(line.strip()[:300]),
                    )
                )
                break
    return hits


def _declared_text_files(root: Path, declared: dict[str, Any]) -> list[TextFile]:
    """目标成员声明的全部文本文件（正文另算，这里给附件与脚本）。"""

    result: list[TextFile] = []
    for role in ("references", "scripts", "assets"):
        resources = declared.get(role) or {}
        if not isinstance(resources, dict):
            continue
        for entry in resources.values():
            if not isinstance(entry, dict):
                continue
            relative = entry.get("path")
            if not isinstance(relative, str):
                continue
            if PurePosixPath(relative).suffix.lower() not in _TEXT_SUFFIXES:
                continue
            path = _package_path(root, relative)
            size = 0
            if path is not None:
                try:
                    size = path.stat().st_size
                except OSError:
                    size = 0
            result.append(TextFile(path=relative, role=role, size=size))
    return result


def collect_facts(
    *,
    package: Path,
    raw_definition: dict[str, Any],
    declared: dict[str, Any],
    files: list[str],
) -> PackageFacts:
    """采集目标成员的取证事实。

    Args:
        package: ability 包根目录
        raw_definition: ``ability.yaml`` 解析后的原始映射（未做模型归一）
        declared: 目标成员的声明映射（``title`` / ``description`` / ``body`` / …）
        files: 整树文件清单（已由调用方做过可移植性校验）

    Returns:
        :class:`PackageFacts`；解析失败只记 ``notes``，不抛异常
    """

    body = declared.get("body") or {}
    body_path = body.get("path") if isinstance(body, dict) else None
    facts = PackageFacts(ability_definition=raw_definition, files=files)
    if not isinstance(body_path, str):
        facts.notes.append("定义面未给出 body.path，正文无法定位")
        return facts

    facts.body_path = body_path
    facts.declared = declared
    body_file = _package_path(package, body_path)
    text = _read_text(body_file) if body_file is not None else None
    if text is None:
        facts.notes.append(f"正文读不出来: {body_path}")
        return facts

    facts.body_text = text
    facts.body_chars = len(text)
    facts.body_sha256 = "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()
    frontmatter, error = parse_frontmatter(text)
    facts.frontmatter = frontmatter
    facts.frontmatter_error = error
    facts.referenced = _extract_links(text, body_path, package)

    referenced_paths = {item.path for item in facts.referenced if item.path}
    declared_refs = declared.get("references") or {}
    if isinstance(declared_refs, dict):
        for entry in declared_refs.values():
            if isinstance(entry, dict) and isinstance(entry.get("path"), str):
                if entry["path"] not in referenced_paths:
                    facts.orphans.append(entry["path"])

    scripts = declared.get("scripts") or {}
    if isinstance(scripts, dict):
        for entry in scripts.values():
            if isinstance(entry, dict) and isinstance(entry.get("path"), str):
                facts.scripts.append(_scan_script(package, entry["path"]))

    facts.text_files = _declared_text_files(package, declared)

    scanned: set[str] = {body_path}
    facts.suspicious.extend(_scan_suspicious(body_path, text))
    for item in facts.text_files:
        if item.path in scanned:
            continue
        scanned.add(item.path)
        target = _package_path(package, item.path)
        if target is None:
            facts.notes.append(f"扫描跳过（路径越界）: {item.path}")
            continue
        content = _read_text(target)
        if content is None:
            facts.notes.append(f"扫描跳过（读不出来）: {item.path}")
            continue
        facts.suspicious.extend(_scan_suspicious(item.path, content))

    return facts
