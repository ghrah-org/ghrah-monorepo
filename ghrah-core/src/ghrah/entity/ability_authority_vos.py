"""Core 能力权威服务动作的结构化输出 VO。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from ghrah.entity.common import VO


def _dict() -> dict[str, Any]:
    """构造独立对象默认值。"""
    return {}


def _list() -> list[dict[str, Any]]:
    """构造独立列表默认值。"""
    return []


@dataclass(frozen=True, slots=True)
class AbilitySnapshotOpenVO(VO):
    """只读能力快照的凭据、对象和文件清单。"""

    snapshot_id: str | None = None
    subject: dict[str, Any] = field(default_factory=_dict)
    entries: list[dict[str, Any]] = field(default_factory=_list)
    digest_algorithm: str | None = None


@dataclass(frozen=True, slots=True)
class AbilitySnapshotReadVO(VO):
    """只读能力快照一页完整文件。"""

    subject: dict[str, Any] = field(default_factory=_dict)
    entries: list[dict[str, Any]] = field(default_factory=_list)
    next_cursor: str | None = None
    complete: bool = False


@dataclass(frozen=True, slots=True)
class AbilityCandidateUploadVO(VO):
    """候选归档上传的幂等进度。"""

    upload_id: str | None = None
    status: str | None = None
    next_offset: int = 0
    max_chunk_bytes: int = 0
    expires_at: str | None = None
    total_bytes: int | None = None
    candidate_id: str | None = None


@dataclass(frozen=True, slots=True)
class AbilityCandidateAppendVO(VO):
    """候选归档分块追加的幂等进度。"""

    upload_id: str | None = None
    status: str | None = None
    next_offset: int = 0
    max_chunk_bytes: int = 0
    expires_at: str | None = None
    total_bytes: int | None = None
    candidate_id: str | None = None


@dataclass(frozen=True, slots=True)
class AbilityCandidateVO(VO):
    """不可变候选身份、基线与差异路径。"""

    candidate_id: str | None = None
    digest: str | None = None
    state: str | None = None
    baseline: dict[str, Any] = field(default_factory=_dict)
    origin: dict[str, Any] = field(default_factory=_dict)
    changed_paths: list[str] = field(default_factory=list)
    created_at: str | None = None
    updated_at: str | None = None
    version_id: str | None = None


@dataclass(frozen=True, slots=True)
class AbilityCandidateGetVO(VO):
    """按标识读取的候选身份、基线与差异路径。"""

    candidate_id: str | None = None
    digest: str | None = None
    state: str | None = None
    baseline: dict[str, Any] = field(default_factory=_dict)
    origin: dict[str, Any] = field(default_factory=_dict)
    changed_paths: list[str] = field(default_factory=list)
    created_at: str | None = None
    updated_at: str | None = None
    version_id: str | None = None


@dataclass(frozen=True, slots=True)
class AbilityCandidateLookupVO(VO):
    """按创建请求键读取的已完成候选身份。"""

    candidate_id: str | None = None
    digest: str | None = None
    state: str | None = None
    baseline: dict[str, Any] = field(default_factory=_dict)
    origin: dict[str, Any] = field(default_factory=_dict)
    changed_paths: list[str] = field(default_factory=list)
    created_at: str | None = None
    updated_at: str | None = None
    version_id: str | None = None


@dataclass(frozen=True, slots=True)
class AbilityPromotionVO(VO):
    """人工发布尝试的幂等结果。"""

    promotion_id: str | None = None
    status: str | None = None
    version_id: str | None = None
    version_label: str | None = None
    retryable: bool = False


@dataclass(frozen=True, slots=True)
class AbilityPromotionGetVO(VO):
    """按幂等键查询的人工发布结果。"""

    promotion_id: str | None = None
    status: str | None = None
    version_id: str | None = None
    version_label: str | None = None
    retryable: bool = False


@dataclass(frozen=True, slots=True)
class AbilityVersionListVO(VO):
    """权威库已发布版本列表。"""

    versions: list[dict[str, Any]] = field(default_factory=_list)


@dataclass(frozen=True, slots=True)
class AgentEvidenceReadVO(VO):
    """固定执行代的一页规范化只读证据。"""

    source: dict[str, Any] = field(default_factory=_dict)
    items: list[dict[str, Any]] = field(default_factory=_list)
    next_cursor: str | None = None
    complete: bool = False
    omitted_count: int = 0


__all__ = [
    "AgentEvidenceReadVO",
    "AbilityCandidateAppendVO",
    "AbilityCandidateGetVO",
    "AbilityCandidateLookupVO",
    "AbilityCandidateUploadVO",
    "AbilityCandidateVO",
    "AbilityPromotionGetVO",
    "AbilityPromotionVO",
    "AbilitySnapshotOpenVO",
    "AbilitySnapshotReadVO",
    "AbilityVersionListVO",
]
