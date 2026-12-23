"""质检领域值对象与规范化摘要工具。"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Any

SUBJECT_KINDS = ("ability_candidate", "ability_version")
DIGEST_PREFIX = "sha256:"


def canonical_bytes(value: Any) -> bytes:
    """把 JSON 值编码为键排序、无多余空白的 UTF-8 规范字节。"""
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")


def sha256_digest(value: Any) -> str:
    """返回 JSON 值的带算法前缀 SHA-256 摘要。"""
    return DIGEST_PREFIX + hashlib.sha256(canonical_bytes(value)).hexdigest()


def is_digest(value: object) -> bool:
    """判断值是否为 64 位小写十六进制 SHA-256 摘要。"""
    if not isinstance(value, str) or not value.startswith(DIGEST_PREFIX):
        return False
    payload = value[len(DIGEST_PREFIX) :]
    return len(payload) == 64 and all(char in "0123456789abcdef" for char in payload)


@dataclass(frozen=True, slots=True)
class SubjectRef:
    """一次检查固定的不可变对象身份。"""

    kind: str
    id: str
    digest: str

    def to_dict(self) -> dict[str, str]:
        """返回线格式对象引用。"""
        return {"kind": self.kind, "id": self.id, "digest": self.digest}


@dataclass(frozen=True, slots=True)
class SnapshotEntry:
    """快照内单个文件；路径已由适配器规范化并验证。"""

    path: str
    sha256: str
    data: bytes


@dataclass(frozen=True, slots=True)
class SnapshotView:
    """质检唯一认识的只读快照视图。"""

    subject: SubjectRef
    canonical_digest: str
    entries: tuple[SnapshotEntry, ...]


@dataclass(frozen=True, slots=True)
class Finding:
    """报告中的一条可定位发现。"""

    id: str
    source: str
    code: str
    severity: str
    member: str
    explanation: str
    line: int | None = None
    excerpt: str | None = None
    suggestion: str | None = None
    verbatim: bool | None = None

    def to_dict(self) -> dict[str, Any]:
        """只输出存在的可选字段，保持报告线格式稳定。"""
        result: dict[str, Any] = {
            "id": self.id,
            "source": self.source,
            "code": self.code,
            "severity": self.severity,
            "member": self.member,
            "explanation": self.explanation,
        }
        if self.line is not None:
            result["line"] = self.line
        if self.excerpt is not None:
            result["excerpt"] = self.excerpt
        if self.suggestion is not None:
            result["suggestion"] = self.suggestion
        if self.verbatim is not None:
            result["verbatim"] = self.verbatim
        return result
