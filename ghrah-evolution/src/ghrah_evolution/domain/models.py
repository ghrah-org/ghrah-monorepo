"""自进化的值对象、规范化摘要与业务错误。"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

DIGEST_PREFIX = "sha256:"
IDEMPOTENCY_KEY = re.compile(r"^[A-Za-z0-9._:-]{8,128}$")
TARGET_MEMBER = re.compile(r"^skills/([a-z0-9]+(?:-[a-z0-9]+)*)/SKILL\.md$")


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
    """判断值是否为完整的小写 SHA-256 引用。"""
    if not isinstance(value, str) or not value.startswith(DIGEST_PREFIX):
        return False
    payload = value[len(DIGEST_PREFIX) :]
    return len(payload) == 64 and all(char in "0123456789abcdef" for char in payload)


def utc_timestamp(value: datetime) -> str:
    """把带时区时间格式化为 UTC RFC3339 秒精度。"""
    if value.tzinfo is None:
        raise ValueError("领域时间必须带时区")
    return value.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_timestamp(value: str) -> datetime:
    """解析领域输出的 UTC RFC3339 秒精度时间。"""
    return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)


class EvolutionError(Exception):
    """可以无损映射为 ProviderFault 的同步业务拒绝。"""

    def __init__(self, code: str, message: str, *, details: dict[str, object] | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details or {}


@dataclass(frozen=True, slots=True)
class TargetRef:
    """运行固定指向的一份已发布 Ability 版本和单个 Skill 成员。"""

    version_id: str
    digest: str
    member: str

    def to_dict(self) -> dict[str, str]:
        """返回持久化与线格式对象。"""
        return {
            "kind": "ability_version",
            "id": self.version_id,
            "digest": self.digest,
            "member": self.member,
        }


@dataclass(frozen=True, slots=True)
class SourceRef:
    """运行固定读取的一代 Agent 执行前缀。"""

    project_id: str
    agent_id: str
    branch_id: str
    execution_generation: int
    through_turn_id: str

    def to_dict(self) -> dict[str, object]:
        """返回秩序无关的固定来源引用。"""
        return {
            "project_id": self.project_id,
            "agent_id": self.agent_id,
            "branch_id": self.branch_id,
            "execution_generation": self.execution_generation,
            "through_turn_id": self.through_turn_id,
        }
