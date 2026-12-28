# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""任务视图 VO：五阶段详情页的公开输出对象。"""

from __future__ import annotations

from dataclasses import dataclass

from ghrah_evolution.entity.values import UNSET, ObjectValue, Scalar, UnsetType

__all__ = [
    "CapabilitiesVO",
    "ContextMetaVO",
    "MemberAnalysisVO",
    "MemberSubtaskVO",
    "MemberSynthesisVO",
    "MemberVO",
    "StageBytesVO",
    "StageStateVO",
    "StagesVO",
    "StorageBytesVO",
    "StorageRowsVO",
    "StorageVO",
    "TaskViewGetVO",
    "TaskViewTaskVO",
    "ViewSubtaskVO",
]


@dataclass(frozen=True, slots=True)
class TaskViewTaskVO:
    """任务视图中的任务行。"""

    task_id: str
    status: str
    created_at: str
    started_at: str | None
    finished_at: str | None
    duration_ms: int | None
    running_since: str | None
    result_version: str | None
    error_code: str | None
    error_detail: str | None
    revision: int


@dataclass(frozen=True, slots=True)
class ContextMetaVO:
    """任务公共上下文的元信息。"""

    schema_version: int
    revision: int
    sha256: str
    bytes: int
    created_at: str
    updated_at: str


@dataclass(frozen=True, slots=True)
class MemberSubtaskVO:
    """成员的子任务进度。"""

    status: str
    attempts: int
    last_error: str | None
    updated_at: str


@dataclass(frozen=True, slots=True)
class MemberAnalysisVO:
    """成员分析结果计数。"""

    status: Scalar
    records: int
    rejected: int


@dataclass(frozen=True, slots=True)
class MemberSynthesisVO:
    """成员补丁合成计数。"""

    status: Scalar
    patches: int
    changed_files: int


@dataclass(frozen=True, slots=True)
class MemberVO:
    """任务视图中的成员索引。"""

    key: str
    type: str
    member_sha256: Scalar
    subtask: MemberSubtaskVO | None
    analysis: MemberAnalysisVO | None
    synthesis: MemberSynthesisVO | None


@dataclass(frozen=True, slots=True)
class ViewSubtaskVO:
    """任务视图中的子任务行。"""

    member_key: str
    member_type: str
    member_sha256: str
    status: str
    attempts: int
    last_error: str | None
    updated_at: str


@dataclass(frozen=True, slots=True)
class StageStateVO:
    """一个阶段的状态与原始 payload（对象树）。"""

    stage: str
    status: str
    revision: int
    schema_version: int
    payload_sha256: str
    created_at: str
    updated_at: str
    payload_bytes: int
    payload: ObjectValue


@dataclass(frozen=True, slots=True)
class StagesVO:
    """已落库的阶段状态；不存在的阶段编码时省略该键。"""

    ingest: StageStateVO | UnsetType = UNSET
    analysis: StageStateVO | UnsetType = UNSET
    synthesis: StageStateVO | UnsetType = UNSET
    aggregate: StageStateVO | UnsetType = UNSET
    evaluation: StageStateVO | UnsetType = UNSET


@dataclass(frozen=True, slots=True)
class StageBytesVO:
    """各阶段 payload 字节数；不存在的阶段省略该键。"""

    ingest: int | UnsetType = UNSET
    analysis: int | UnsetType = UNSET
    synthesis: int | UnsetType = UNSET
    aggregate: int | UnsetType = UNSET
    evaluation: int | UnsetType = UNSET


@dataclass(frozen=True, slots=True)
class StorageRowsVO:
    """各表行数。"""

    tasks: int
    task_context: int
    subtasks: int
    task_state: int


@dataclass(frozen=True, slots=True)
class StorageBytesVO:
    """存储字节统计。"""

    context: int
    stages: StageBytesVO
    stage_total: int
    context_plus_stages: int


@dataclass(frozen=True, slots=True)
class StorageVO:
    """任务视图的存储统计。"""

    measure: str
    rows: StorageRowsVO
    bytes: StorageBytesVO


@dataclass(frozen=True, slots=True)
class CapabilitiesVO:
    """任务视图可执行动作的能力标记。"""

    start: bool
    retry: bool
    cancel: bool
    adopt: bool
    rollback: bool
    refresh: bool
    download_artifacts: bool


@dataclass(frozen=True, slots=True)
class TaskViewGetVO:
    """任务详情页全量视图。"""

    schema_version: str
    task: TaskViewTaskVO
    context: ObjectValue
    context_meta: ContextMetaVO
    members: tuple[MemberVO, ...]
    subtasks: tuple[ViewSubtaskVO, ...]
    stages: StagesVO
    stage_order: tuple[str, ...]
    report: ObjectValue | None
    storage: StorageVO
    capabilities: CapabilitiesVO
    etag: str
