"""Core 能力权威版本、快照、候选与发布动作的输入 DTO。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from ghrah.entity.common import DTO

AUTHORITY_ACTIONS = (
    "ability_snapshot_open",
    "ability_snapshot_read",
    "ability_candidate_begin",
    "ability_candidate_append",
    "ability_candidate_finish",
    "ability_candidate_get",
    "ability_candidate_lookup",
    "ability_promote",
    "ability_promotion_get",
    "ability_version_list",
    "agent_evidence_read",
)


@dataclass(frozen=True, slots=True)
class AbilitySnapshotOpenDTO(DTO):
    """打开不可变能力快照的输入。"""

    ref: dict[str, Any]


@dataclass(frozen=True, slots=True)
class AbilitySnapshotReadDTO(DTO):
    """读取不可变能力快照页的输入。"""

    snapshot_id: str
    max_bytes: int
    cursor: str | None = None


@dataclass(frozen=True, slots=True)
class AbilityCandidateBeginDTO(DTO):
    """开始候选归档上传的输入。"""

    request_key: str
    baseline: dict[str, Any]
    origin: dict[str, Any]
    upload: dict[str, Any]


@dataclass(frozen=True, slots=True)
class AbilityCandidateAppendDTO(DTO):
    """追加候选归档分块的输入。"""

    upload_id: str
    offset: int
    data_base64: str
    chunk_sha256: str


@dataclass(frozen=True, slots=True)
class AbilityCandidateFinishDTO(DTO):
    """完成候选归档上传的输入。"""

    upload_id: str
    total_bytes: int
    archive_sha256: str


@dataclass(frozen=True, slots=True)
class AbilityCandidateGetDTO(DTO):
    """读取候选身份的输入。"""

    candidate_id: str


@dataclass(frozen=True, slots=True)
class AbilityCandidateLookupDTO(DTO):
    """按请求键查询候选的输入。"""

    request_key: str


@dataclass(frozen=True, slots=True)
class AbilityPromoteDTO(DTO):
    """将暂存候选人工晋级为版本。"""

    candidate_id: str
    expected_digest: str
    idempotency_key: str


@dataclass(frozen=True, slots=True)
class AbilityPromotionGetDTO(DTO):
    """按幂等键查询人工发布结果。"""

    idempotency_key: str


@dataclass(frozen=True, slots=True)
class AbilityVersionListDTO(DTO):
    """列出全部权威版本的输入。"""


@dataclass(frozen=True, slots=True)
class AgentEvidenceReadDTO(DTO):
    """读取固定执行代证据前缀的输入。"""

    source: dict[str, Any]
    cursor: str | None = None
    limit: int = 200


__all__ = [
    "AgentEvidenceReadDTO",
    "AUTHORITY_ACTIONS",
    "AbilityCandidateAppendDTO",
    "AbilityCandidateBeginDTO",
    "AbilityCandidateFinishDTO",
    "AbilityCandidateGetDTO",
    "AbilityCandidateLookupDTO",
    "AbilityPromoteDTO",
    "AbilityPromotionGetDTO",
    "AbilitySnapshotOpenDTO",
    "AbilitySnapshotReadDTO",
    "AbilityVersionListDTO",
]
