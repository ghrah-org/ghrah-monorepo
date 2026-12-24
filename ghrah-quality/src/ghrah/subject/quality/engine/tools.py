# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""只读工具面：让引擎能自己决定看什么，但只能看到包内文件。

三个工具都走同一个路径闸门：只接受包内相对路径，``..``、绝对路径、越过包根的
符号链接一律拒绝。这不是"防君子"——模型会认真尝试 ``../../etc/passwd``。
"""

from __future__ import annotations

import json
import re
from pathlib import Path, PurePosixPath
from typing import Any

from ghrah.subject.quality.errors import QualityEngineError

__all__ = ["PackageToolbox", "TOOL_NAMES"]

TOOL_NAMES = ("read_file", "list_dir", "grep")

_MAX_FILE_BYTES = 512 * 1024
_MAX_READ_CHARS = 40_000
_MAX_GREP_HITS = 100


class PackageToolbox:
    """限定在包根内的只读工具集。

    Args:
        root: ability 包根目录（已解析为绝对路径）
    """

    def __init__(self, root: Path) -> None:
        self._root = Path(root).resolve()

    @property
    def schemas(self) -> list[dict[str, Any]]:
        """OpenAI 风格的 function calling schema。"""

        return [
            {
                "type": "function",
                "function": {
                    "name": "read_file",
                    "description": (
                        "读取包内一个文本文件（UTF-8，可分片）；"
                        "正文已随首条消息给出时不要重复读取。"
                    ),
                    "parameters": {
                        "type": "object",
                        "additionalProperties": False,
                        "properties": {
                            "path": {
                                "type": "string",
                                "description": "包内相对路径，如 skills/research/SKILL.md",
                            },
                            "offset": {
                                "type": "integer",
                                "description": "起始字符偏移，默认 0",
                            },
                            "limit": {
                                "type": "integer",
                                "description": f"最多返回的字符数，默认 {_MAX_READ_CHARS}",
                            },
                        },
                        "required": ["path"],
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "list_dir",
                    "description": "列出包内一个目录的直接子项（文件 / 目录 / 大小）。",
                    "parameters": {
                        "type": "object",
                        "additionalProperties": False,
                        "properties": {
                            "path": {
                                "type": "string",
                                "description": '包内相对目录路径；缺省或 "." 表示包根',
                            }
                        },
                        "required": [],
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "grep",
                    "description": "在包内文本文件里按正则检索，返回命中的文件、行号与整行内容。",
                    "parameters": {
                        "type": "object",
                        "additionalProperties": False,
                        "properties": {
                            "pattern": {"type": "string", "description": "Python 正则"},
                            "path": {
                                "type": "string",
                                "description": "限定搜索的包内相对路径（文件或目录），缺省为包根",
                            },
                            "ignore_case": {"type": "boolean", "description": "是否忽略大小写"},
                            "max_hits": {
                                "type": "integer",
                                "description": f"最多命中条数，默认 50，上限 {_MAX_GREP_HITS}",
                            },
                        },
                        "required": ["pattern"],
                    },
                },
            },
        ]

    def call(self, name: str, arguments: dict[str, Any]) -> str:
        """执行一次工具调用，返回 JSON 文本（失败也返回 JSON，让模型能自我纠正）。

        Args:
            name: 工具名
            arguments: 工具参数

        Returns:
            JSON 文本
        """

        try:
            if name == "read_file":
                return self._read_file(arguments)
            if name == "list_dir":
                return self._list_dir(arguments)
            if name == "grep":
                return self._grep(arguments)
        except (OSError, ValueError) as exc:
            return _error(str(exc))
        return _error(f"未知工具: {name}")

    # ── 路径闸门 ──

    def _resolve(self, relative: str) -> Path:
        """把包内相对路径解析成真实路径，越界即拒。"""

        if not isinstance(relative, str):
            raise ValueError("path 必须是字符串")
        cleaned = relative.replace("\\", "/").strip()
        if not cleaned or cleaned == ".":
            return self._root
        posix = PurePosixPath(cleaned)
        if posix.is_absolute():
            raise ValueError("只接受包内相对路径，拒绝绝对路径")
        if ".." in posix.parts:
            raise ValueError("拒绝包含 `..` 的路径")
        target = (self._root / Path(*posix.parts)).resolve()
        if target != self._root and not target.is_relative_to(self._root):
            raise ValueError("路径越出包根")
        return target

    # ── 工具实现 ──

    def _read_file(self, arguments: dict[str, Any]) -> str:
        """读取文本文件的一个分片。"""

        target = self._resolve(str(arguments.get("path", "")))
        if not target.is_file():
            return _error(f"不是文件: {arguments.get('path')}")
        size = target.stat().st_size
        if size > _MAX_FILE_BYTES:
            return _error(f"文件超过 {_MAX_FILE_BYTES} 字节，拒绝读取")
        try:
            text = target.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            return _error("不是 UTF-8 文本文件")
        if "\x00" in text:
            # UTF-8 能解码的二进制也会带 NUL；喂给模型只会浪费上下文。
            return _error("不是文本文件（含 NUL 字节）")
        offset = max(0, int(arguments.get("offset") or 0))
        limit = min(_MAX_READ_CHARS, max(1, int(arguments.get("limit") or _MAX_READ_CHARS)))
        chunk = text[offset : offset + limit]
        return json.dumps(
            {
                "ok": True,
                "path": str(arguments.get("path")),
                "offset": offset,
                "returned": len(chunk),
                "total": len(text),
                "truncated": offset + len(chunk) < len(text),
                "content": chunk,
            },
            ensure_ascii=False,
        )

    def _list_dir(self, arguments: dict[str, Any]) -> str:
        """列出目录直接子项。"""

        target = self._resolve(str(arguments.get("path") or "."))
        if not target.is_dir():
            return _error(f"不是目录: {arguments.get('path')}")
        entries: list[dict[str, Any]] = []
        for entry in sorted(target.iterdir(), key=lambda item: item.name):
            info: dict[str, Any] = {"name": entry.name}
            try:
                if entry.is_dir():
                    info["kind"] = "dir"
                elif entry.is_file():
                    info["kind"] = "file"
                    info["size"] = entry.stat().st_size
                else:
                    info["kind"] = "other"
            except OSError:
                info["kind"] = "unknown"
            entries.append(info)
        return json.dumps(
            {"ok": True, "path": str(arguments.get("path") or "."), "entries": entries},
            ensure_ascii=False,
        )

    def _grep(self, arguments: dict[str, Any]) -> str:
        """按正则检索文本文件。"""

        pattern_text = arguments.get("pattern")
        if not isinstance(pattern_text, str) or not pattern_text:
            return _error("pattern 必须是非空字符串")
        flags = re.IGNORECASE if arguments.get("ignore_case") else 0
        try:
            pattern = re.compile(pattern_text, flags)
        except re.error as exc:
            return _error(f"正则非法: {exc}")
        max_hits = min(_MAX_GREP_HITS, max(1, int(arguments.get("max_hits") or 50)))
        base = self._resolve(str(arguments.get("path") or "."))
        files = [base] if base.is_file() else self._walk(base)

        hits: list[dict[str, Any]] = []
        for path in files:
            text = self._safe_text(path)
            if text is None:
                continue
            relative = path.relative_to(self._root).as_posix()
            for number, line in enumerate(text.splitlines(), start=1):
                if pattern.search(line):
                    hits.append({"path": relative, "line": number, "text": line.strip()[:300]})
                    if len(hits) >= max_hits:
                        return json.dumps(
                            {"ok": True, "hits": hits, "truncated": True}, ensure_ascii=False
                        )
        return json.dumps({"ok": True, "hits": hits, "truncated": False}, ensure_ascii=False)

    def _walk(self, base: Path) -> list[Path]:
        """遍历目录下的普通文件（不跟随链接）。"""

        if not base.is_dir():
            return []
        result: list[Path] = []
        for path in sorted(base.rglob("*")):
            if path.is_symlink() or not path.is_file():
                continue
            if "__pycache__" in path.parts:
                continue
            result.append(path)
        return result

    @staticmethod
    def _safe_text(path: Path) -> str | None:
        """读文本；二进制或超限返回 None。"""

        try:
            if path.stat().st_size > _MAX_FILE_BYTES:
                return None
            return path.read_text(encoding="utf-8")
        except OSError, UnicodeDecodeError:
            return None


def _error(detail: str) -> str:
    """工具错误的标准 JSON 形状。"""

    return json.dumps({"ok": False, "error": detail}, ensure_ascii=False)


def require_tool(name: str) -> None:
    """确认工具名在允许集合内。

    Raises:
        QualityEngineError: 未知工具
    """

    if name not in TOOL_NAMES:
        raise QualityEngineError(f"未知工具: {name}")
