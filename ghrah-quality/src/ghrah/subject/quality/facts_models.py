# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""取证事实的 Pydantic 模型：只描述机械事实，不表达任何判定结论。"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field

__all__ = [
    "PackageFacts",
    "ReferencedPath",
    "ScriptFacts",
    "SuspiciousLine",
    "TextFile",
]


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

    def prompt_view(self) -> dict[str, Any]:
        """给出喂给引擎的事实视图（**不含正文**）。

        正文已经在首条用户消息里单独给了一次；再塞进 facts JSON 只会让同一份文本
        出现两遍、白烧上下文。这里只留正文的定位与完整性信息。

        Returns:
            可直接 JSON 序列化的事实映射
        """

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
            "body_sha256": self.body_sha256,
        }
