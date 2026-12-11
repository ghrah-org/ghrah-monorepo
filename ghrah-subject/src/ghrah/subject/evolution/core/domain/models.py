# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""能力自进化的值对象。

本模块只放纯数据，不读数据库、不写文件、不调用模型。``SessionTrajectory``
是轨迹重建的输出；后续目标识别与会话 outcome 在此之上追加 ``goal`` 与
``outcome``，不得改写 ``transcript`` 与 ``segments`` 的事实。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ghrah.subject.evolution.core.domain.errors import GoalDecisionError

__all__ = [
    "AbilityBase",
    "AbilityUse",
    "BranchRef",
    "GoalDecision",
    "GoalFilterReport",
    "GoalRecord",
    "Label",
    "LabelRecord",
    "MemberBase",
    "MemberExtraction",
    "MemberUse",
    "Outcome",
    "OutcomeRecord",
    "Patch",
    "RubricVerdict",
    "Segment",
    "SessionRef",
    "SessionTrajectory",
    "SourceInfo",
    "StateRecord",
    "StateView",
    "SubtaskRecord",
    "SubtaskView",
    "TaskBundle",
    "TaskContextRecord",
    "TaskRecord",
    "ToolBinding",
    "ToolCall",
    "TranscriptLine",
]

TASK_STATUSES: frozenset[str] = frozenset(
    {
        "created",
        "queued",
        "ingesting",
        "analyzing",
        "running",
        "aggregating",
        "evaluating",
        "done",
        "rejected",
        "failed",
    }
)
"""任务状态机。"""

SUBTASK_STATUSES: frozenset[str] = frozenset(
    {"pending", "running", "succeeded", "failed", "skipped"}
)
"""成员子任务状态机。"""

STATE_STAGES: frozenset[str] = frozenset(
    {"ingest", "analysis", "synthesis", "aggregate", "evaluation"}
)
"""任务阶段；成功路径恰好五行。"""

STATE_STATUSES: frozenset[str] = frozenset({"running", "succeeded", "failed", "skipped"})
"""阶段状态机。"""

TASK_TYPES: frozenset[str] = frozenset(
    {"retrieval", "generation", "analysis", "operation", "qa", "other"}
)
"""P0 允许的任务类型。"""

CONFIDENCE_LEVELS: frozenset[str] = frozenset({"high", "medium", "low"})
"""证据置信度。"""

EXCLUSION_REASONS: frozenset[str] = frozenset(
    {"no_task", "small_talk", "meta_question", "system_test", "aborted", "other"}
)
"""`relevant=false` 时允许的排除原因。"""

FILTER_STATUSES: frozenset[str] = frozenset({"included", "excluded", "needs_review"})
"""目标识别的相关性状态。"""


@dataclass(frozen=True, slots=True)
class ToolCall:
    """一次 assistant 工具调用。"""

    id: str
    name: str
    arguments: dict[str, Any]


@dataclass(frozen=True, slots=True)
class TranscriptLine:
    """标准轨迹的一行。

    ``data`` 是工具结果的 Python repr 解析值；``content`` 保留原文，便于审计。
    对非 tool 行 ``data`` 为 ``None``。
    """

    turn: int
    role: str
    content: str = ""
    reasoning: str = ""
    tool_calls: tuple[ToolCall, ...] = ()
    tool_name: str = ""
    tool_call_id: str = ""
    success: bool = True
    data: Any = None


@dataclass(frozen=True, slots=True)
class Segment:
    """同一任务内的一个用户轮次段；不是独立任务或 outcome 单位。"""

    index: int
    start_turn: int
    end_turn: int
    message_id: str | None = None
    delivery_id: str | None = None
    kind: str = "task"
    feedback: dict[str, Any] | None = None


@dataclass(frozen=True, slots=True)
class MemberUse:
    """成员在一次会话中的参与事实。"""

    key: str
    type: str = "unknown"
    loaded_turns: tuple[int, ...] = ()
    references_read: tuple[str, ...] = ()
    called: int = 0
    failed: int = 0


@dataclass(frozen=True, slots=True)
class AbilityUse:
    """一个 ability 包在一次会话中的成员集合。"""

    full_name: str
    version: str | None
    version_digest: str | None
    members: tuple[MemberUse, ...] = ()


@dataclass(frozen=True, slots=True)
class ToolBinding:
    """工具名到成员与包身份的只读映射。"""

    tool_name: str
    alias: str
    member: str
    member_type: str
    full_name: str | None
    version: str | None
    version_digest: str | None


@dataclass(frozen=True, slots=True)
class BranchRef:
    """会话分支的只读视图。"""

    branch_id: str
    name: str
    head_node_id: str | None
    lifecycle: str
    parent_branch_id: str | None


@dataclass(frozen=True, slots=True)
class SessionRef:
    """会话及其分支的只读视图。"""

    session_id: str
    agent_name: str
    name: str | None
    root_node_id: str | None
    active_branch_id: str | None
    lifecycle: str
    system_prompt: str | None
    created_at: str | None
    branches: tuple[BranchRef, ...] = ()


@dataclass(frozen=True, slots=True)
class SourceInfo:
    """会话库的只读摘要。"""

    path: Path
    context_schema_version: int | None
    ability_tree_schema_version: int | None
    session_count: int
    node_count: int


@dataclass(frozen=True, slots=True)
class SessionTrajectory:
    """轨迹重建输出的单条会话轨迹（一个 session 分支 = 一个任务）。"""

    traj_id: str
    session_id: str
    branch_id: str
    started_at: str | None
    ended_at: str | None
    turn_count: int
    model: str | None
    terminated_by: str
    task_summary: str
    transcript: tuple[TranscriptLine, ...]
    segments: tuple[Segment, ...]
    abilities: tuple[AbilityUse, ...] = ()
    surface_source: str = "heuristic"
    surface_confidence: str = "low"
    signals: dict[str, Any] = field(default_factory=dict)
    replayable: bool = False
    multi_task: bool = False


@dataclass(frozen=True, slots=True)
class MemberBase:
    """基线包中的一个成员。"""

    key: str
    type: str
    sha256: str


@dataclass(frozen=True, slots=True)
class AbilityBase:
    """任务创建时冻结的基线 ability 视图。"""

    full_name: str
    version: str
    digest: str
    package_root: Path
    members: tuple[MemberBase, ...]


@dataclass(frozen=True, slots=True)
class TaskRecord:
    """``tasks`` 表的一行；只承担任务管理，不存 ability 与上下文。"""

    task_id: str
    status: str
    created_at: str
    started_at: str | None = None
    finished_at: str | None = None
    running_since: str | None = None
    result_version: str | None = None
    error_code: str | None = None
    error_detail: str | None = None
    revision: int = 0


@dataclass(frozen=True, slots=True)
class SubtaskRecord:
    """``subtasks`` 表的一行。"""

    task_id: str
    member_key: str
    member_type: str
    member_sha256: str
    status: str
    attempts: int = 0
    last_error: str | None = None
    updated_at: str = ""


@dataclass(frozen=True, slots=True)
class TaskContextRecord:
    """``task_context`` 表的一行；保存任务公共输入。"""

    task_id: str
    schema_version: int
    context: dict[str, Any]
    context_sha256: str
    revision: int
    created_at: str
    updated_at: str
    context_bytes: int = 0


@dataclass(frozen=True, slots=True)
class StateRecord:
    """``task_state`` 表的一行；一个任务一个阶段一行。"""

    task_id: str
    stage: str
    status: str
    revision: int
    schema_version: int
    payload: dict[str, Any]
    payload_sha256: str
    created_at: str
    updated_at: str
    payload_bytes: int = 0


@dataclass(frozen=True, slots=True)
class TaskBundle:
    """任务及其上下文、子任务、阶段状态的聚合视图。"""

    task: TaskRecord
    context: TaskContextRecord
    subtasks: tuple[SubtaskRecord, ...]
    states: tuple[StateRecord, ...]


@dataclass(frozen=True, slots=True)
class SubtaskView:
    """子任务反查到的父任务视图。"""

    task: TaskRecord
    subtask: SubtaskRecord


@dataclass(frozen=True, slots=True)
class StateView:
    """阶段状态反查到的父任务视图。"""

    task: TaskRecord
    state: StateRecord


@dataclass(frozen=True, slots=True)
class MemberExtraction:
    """P2/P3 对一条轨迹的成员级提取结果。"""

    role: str
    failure_causes: tuple[dict[str, Any], ...] = ()
    failure_memory: tuple[dict[str, Any], ...] = ()
    lean_path: tuple[dict[str, Any], ...] = ()
    success_memory: tuple[dict[str, Any], ...] = ()
    novel_knowledge: tuple[dict[str, Any], ...] = ()
    out_of_scope: tuple[str, ...] = ()
    scope_note: str = ""


@dataclass(frozen=True, slots=True)
class Patch:
    """单个锚点补丁；``before`` 在目标文件中必须唯一。"""

    file: str
    op: str
    before: str | None
    after: str
    rationale: str = ""


@dataclass(frozen=True, slots=True)
class RubricVerdict:
    """P12 只看用户请求与产出的 T4 评判；不进入训练集。"""

    satisfies: bool | None
    dimensions: dict[str, int]
    confidence: str
    failure_mode: str | None = None
    evidence_turns: tuple[int, ...] = ()
    rationale: str = ""


@dataclass(frozen=True, slots=True)
class GoalDecision:
    """P0 对一条会话的相关性判定。

    ``main_goal`` 允许为空：目标识别会把它降级为 ``needs_review``，而不是直接剔除。
    """

    relevant: bool
    main_goal: str
    task_type: str
    confidence: str
    reason: str | None = None
    evidence_turns: tuple[int, ...] = ()
    rationale: str = ""
    model: str | None = None
    prompt_version: str = "P0-v1"

    def __post_init__(self) -> None:
        if not isinstance(self.relevant, bool):
            raise GoalDecisionError("relevant 必须是 bool")
        if len(self.main_goal) > 120:
            raise GoalDecisionError("main_goal 超过 120 字")
        if self.task_type not in TASK_TYPES:
            raise GoalDecisionError(f"未知 task_type: {self.task_type}")
        if self.confidence not in CONFIDENCE_LEVELS:
            raise GoalDecisionError(f"未知 confidence: {self.confidence}")
        if self.reason is not None and self.reason not in EXCLUSION_REASONS:
            raise GoalDecisionError(f"未知 reason: {self.reason}")
        if any(not isinstance(turn, int) or turn < 1 for turn in self.evidence_turns):
            raise GoalDecisionError("evidence_turns 必须是从 1 起的整数")
        if len(self.rationale) > 200:
            raise GoalDecisionError("rationale 超过 200 字")


@dataclass(frozen=True, slots=True)
class GoalRecord:
    """一条轨迹的 P0 决策与最终相关性状态。"""

    trajectory: SessionTrajectory
    decision: GoalDecision
    filter_status: str

    def __post_init__(self) -> None:
        if self.filter_status not in FILTER_STATUSES:
            raise GoalDecisionError(f"未知 filter_status: {self.filter_status}")


@dataclass(frozen=True, slots=True)
class Outcome:
    """会话级结论；``unknown`` 是一等状态。"""

    status: str
    basis: str
    confidence: str
    failure_mode: str | None = None
    state: str = "provisional"
    conflict: bool = False
    evidence: tuple[dict[str, Any], ...] = ()


# 新代码统一使用 Label；Outcome 是旧名字，保留别名以兼容未迁移的装配层。
Label = Outcome


@dataclass(frozen=True, slots=True)
class OutcomeRecord:
    """一条 included 轨迹的会话结论（旧名，等价于 ``LabelRecord``）。"""

    trajectory: SessionTrajectory
    label: Label

    @property
    def outcome(self) -> Label:
        """兼容旧装配层的字段名；新代码统一用 ``label``。"""
        return self.label


# 新代码统一使用 LabelRecord；旧名字保留为别名。
LabelRecord = OutcomeRecord


@dataclass(frozen=True, slots=True)
class GoalFilterReport:
    """目标识别的汇总；``status`` 供调用方决定是否继续训练。"""

    records: tuple[GoalRecord, ...]
    excluded_ratio: float
    threshold: float
    status: str
    error_code: str | None

    @property
    def total(self) -> int:
        return len(self.records)

    @property
    def included(self) -> tuple[GoalRecord, ...]:
        return tuple(item for item in self.records if item.filter_status == "included")

    @property
    def excluded(self) -> tuple[GoalRecord, ...]:
        return tuple(item for item in self.records if item.filter_status == "excluded")

    @property
    def needs_review(self) -> tuple[GoalRecord, ...]:
        return tuple(item for item in self.records if item.filter_status == "needs_review")
