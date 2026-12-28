# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""Evolution 动作的公开输出 VO。

所有 VO 都是冻结的 dataclass：字段名、顺序即线上 JSON 字段名与顺序。
动态 JSON 段落用 :class:`ObjectValue` / :class:`ArrayValue` 对象承载，
不在契约中出现裸 dict/list。``UNSET`` 字段在编码时整键省略。
"""

from __future__ import annotations

from dataclasses import dataclass

from ghrah_evolution.entity.values import UNSET, ObjectValue, Scalar, UnsetType
from ghrah_evolution.entity.view_results import (
    CapabilitiesVO,
    ContextMetaVO,
    MemberAnalysisVO,
    MemberSubtaskVO,
    MemberSynthesisVO,
    MemberVO,
    StageBytesVO,
    StageStateVO,
    StagesVO,
    StorageBytesVO,
    StorageRowsVO,
    StorageVO,
    TaskViewGetVO,
    TaskViewTaskVO,
    ViewSubtaskVO,
)

__all__ = [
    "ArrayVO",
    "CapabilitiesVO",
    "CatalogTrajectoriesVO",
    "ConfigVO",
    "ContextMetaVO",
    "GoalRecordVO",
    "MemberAnalysisVO",
    "MemberSubtaskVO",
    "MemberSynthesisVO",
    "MemberVO",
    "ModelEndpointVO",
    "RunCancelledVO",
    "RunErrorVO",
    "RunResultVO",
    "StageBytesVO",
    "StageStateVO",
    "StagesVO",
    "StorageBytesVO",
    "StorageRowsVO",
    "StorageVO",
    "TaskAbilityVO",
    "TaskAdoptVO",
    "TaskCancelVO",
    "TaskDetailListVO",
    "TaskDetailSubtaskVO",
    "TaskDetailVO",
    "TaskJobVO",
    "TaskRollbackVO",
    "TaskSummaryPageVO",
    "TaskSummaryVO",
    "TaskViewGetVO",
    "TaskViewTaskVO",
    "TrajectoryVO",
    "ViewSubtaskVO",
]


@dataclass(frozen=True, slots=True)
class ArrayVO:
    """wire 根为 JSON 数组的 VO；``items`` 逐项编码。"""

    items: tuple[object, ...]


@dataclass(frozen=True, slots=True)
class ConfigVO:
    """配置查询结果。"""

    root: str
    default_model: str
    mode: str


@dataclass(frozen=True, slots=True)
class TrajectoryVO:
    """轨迹目录中的一条分支。"""

    session_id: str
    project_id: str
    project_name: str
    branch_id: str
    title: str
    node_count: int
    started_at: str
    updated_at: str
    ability_names: tuple[str, ...]
    source_db: str


@dataclass(frozen=True, slots=True)
class CatalogTrajectoriesVO(ArrayVO):
    """轨迹目录查询结果；wire 根为数组。"""

    items: tuple[TrajectoryVO, ...]


@dataclass(frozen=True, slots=True)
class ModelEndpointVO:
    """模型端点目录项（服务内部使用，不单独暴露动作）。"""

    name: str
    model_name: str
    api_format: str


@dataclass(frozen=True, slots=True)
class TaskAbilityVO:
    """任务摘要中的 ability 身份。"""

    full_name: str | None
    version: str | None


@dataclass(frozen=True, slots=True)
class TaskSummaryVO:
    """任务列表摘要项。"""

    task_id: str
    status: str
    created_at: str
    started_at: str | None
    finished_at: str | None
    duration_ms: int | None
    result_version: str | None
    error_code: str | None
    ability: TaskAbilityVO
    subtask_count: int
    stage_count: int
    decision: str | None
    payload_bytes: int


@dataclass(frozen=True, slots=True)
class TaskSummaryPageVO:
    """摘要视图的一页任务。"""

    items: tuple[TaskSummaryVO, ...]
    next_cursor: str | None


@dataclass(frozen=True, slots=True)
class GoalRecordVO:
    """任务详情中的目标筛选记录。"""

    traj_id: Scalar
    relevant: Scalar
    filter_status: Scalar
    task_type: Scalar
    confidence: Scalar
    main_goal: Scalar
    rationale: Scalar


@dataclass(frozen=True, slots=True)
class TaskDetailSubtaskVO:
    """任务详情中的子任务进度。"""

    member_key: str
    member_type: str
    status: str
    attempts: int
    last_error: str | None


@dataclass(frozen=True, slots=True)
class RunResultVO:
    """任务进入终态后的运行结果摘要。"""

    mode: str
    status: str
    decision: Scalar
    finished_at: str | None


@dataclass(frozen=True, slots=True)
class RunErrorVO:
    """失败任务的错误摘要。"""

    error: str | None
    message: str | None


@dataclass(frozen=True, slots=True)
class RunCancelledVO:
    """被取消任务的标记。"""

    cancelled: bool
    at: str | None


@dataclass(frozen=True, slots=True)
class TaskDetailVO:
    """任务详情；创建任务与读取任务共用同一形状。"""

    task_id: str
    status: str
    error_code: str | None
    ability: ObjectValue
    created_at: str
    started_at: str | None
    result_version: str | None
    pool: ObjectValue
    goal_report: ObjectValue
    goal_records: tuple[GoalRecordVO, ...]
    participation: ObjectValue
    eval_split: ObjectValue
    outcome_count: int
    subtasks: tuple[TaskDetailSubtaskVO, ...]
    job: str
    run_result: RunResultVO | None
    report: ObjectValue | None
    run_error: RunErrorVO | None
    run_cancelled: RunCancelledVO | None
    adoption: ObjectValue | None
    candidate: bool
    candidate_files: tuple[str, ...]
    artifacts: tuple[str, ...]
    evaluation: ObjectValue | None
    decision: str | None


@dataclass(frozen=True, slots=True)
class TaskDetailListVO(ArrayVO):
    """``view="full"`` 的任务列表；wire 根为数组。"""

    items: tuple[TaskDetailVO, ...]


@dataclass(frozen=True, slots=True)
class TaskJobVO:
    """启动或重试任务后的排队回执。"""

    task_id: str
    job: str
    status: str | UnsetType = UNSET


@dataclass(frozen=True, slots=True)
class TaskAdoptVO:
    """采纳回执：已安装事实或“已自动安装”的版本说明。"""

    task_id: str
    full_name: str | None | UnsetType = UNSET
    version: str | None | UnsetType = UNSET
    root: str | None | UnsetType = UNSET
    package_digest: str | None | UnsetType = UNSET
    already_installed: bool | UnsetType = UNSET


@dataclass(frozen=True, slots=True)
class TaskRollbackVO:
    """回退回执。"""

    task_id: str
    version: str
    removed: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class TaskCancelVO:
    """取消回执。"""

    task_id: str
    cancelled: bool
    reason: str | UnsetType = UNSET
