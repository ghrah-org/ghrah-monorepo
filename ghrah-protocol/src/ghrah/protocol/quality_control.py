# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""Ability 质量检查的 wire 契约。

Core 是判定与任务状态的权威；这里只定义**外层包能看到什么**：

- ``create`` 返回 ``(check_id, state, check_dir)``；
- ``status`` / ``list`` 给出运行态与进度；
- ``result`` 给出与 ``report.yaml`` 同形状的准入报告。

报告刻意声明 ``reproducible``：判定来自模型，同一包重跑可能不同。消费方只能按
``check_id`` 引用报告，不得把两份报告的结论当可比数值或做命中缓存。

``pass`` 是 Python 关键字，计数字段用 ``passed`` 承载、以别名 ``pass`` 输出，
与报告契约（``counts: {pass, warn, fail}``）保持一致。
"""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field

__all__ = [
    "QualityCheckHandleView",
    "QualityCheckReportView",
    "QualityCheckState",
    "QualityCheckStatusView",
    "QualityCheckSummaryView",
    "QualityCoverageView",
    "QualityEngineInfoView",
    "QualityEngineProgressView",
    "QualityErrorInfoView",
    "QualityGroupCountsView",
    "QualityGroupStatus",
    "QualityItemSeverity",
    "QualityItemStatus",
    "QualityOperationGroupView",
    "QualityProgressView",
    "QualityReservedItemView",
    "QualitySkillGroupView",
    "QualityStaticItemView",
    "QualityStaticReportView",
    "QualityVerdict",
]


class QualityCheckState(StrEnum):
    """检查任务状态。

    ``pending`` 表示"已创建、等用户显式启动"，此时没有执行者认领它。

    ``invalid`` 是列表扫描对"崩溃残留目录"的只读投影，不是状态机的一环。
    """

    PENDING = "pending"
    QUEUED = "queued"
    RUNNING = "running"
    DONE = "done"
    FAILED = "failed"
    CANCELLED = "cancelled"
    INTERRUPTED = "interrupted"
    STALE = "stale"
    INVALID = "invalid"


class QualityItemSeverity(StrEnum):
    """检查项严重级。"""

    HIGH = "high"
    WARN = "warn"
    INFO = "info"


class QualityItemStatus(StrEnum):
    """检查项结论。``skip`` 表示无法裁决，不是通过。"""

    PASS = "pass"
    FAIL = "fail"
    SKIP = "skip"


class QualityVerdict(StrEnum):
    """准入结论（三档，无加权总分）。"""

    PASS = "pass"
    PASS_WITH_WARN = "pass_with_warn"
    REJECT = "reject"


class QualityGroupStatus(StrEnum):
    """检查组是否已实现。"""

    IMPLEMENTED = "implemented"
    RESERVED = "reserved"


class QualityStaticItemView(BaseModel):
    """一条静态检查结论。"""

    model_config = ConfigDict(extra="forbid")

    id: str
    name: str
    severity: QualityItemSeverity
    status: QualityItemStatus
    detail: str = ""
    location: str = ""
    evidence: list[str] = Field(default_factory=list)
    criterion: str = ""
    """检查点说明（这条检查看什么）。"""
    suggestion: str = ""
    """修复建议（非 pass 项才有）。"""


class QualityGroupCountsView(BaseModel):
    """一组检查的计数（``passed`` 以别名 ``pass`` 输出）。"""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    passed: int = Field(default=0, alias="pass")
    warn: int = 0
    fail: int = 0


class QualityReservedItemView(BaseModel):
    """本版不实现但必须显式声明的检查项。"""

    model_config = ConfigDict(extra="forbid")

    id: str
    reason: str


class QualitySkillGroupView(BaseModel):
    """skill 组检查结果。"""

    model_config = ConfigDict(extra="forbid")

    counts: QualityGroupCountsView = Field(default_factory=QualityGroupCountsView)
    items: list[QualityStaticItemView] = Field(default_factory=list)
    reserved: list[QualityReservedItemView] = Field(default_factory=list)


class QualityOperationGroupView(BaseModel):
    """operation 组检查结果（本版恒为预留）。"""

    model_config = ConfigDict(extra="forbid")

    status: QualityGroupStatus = QualityGroupStatus.RESERVED
    items: list[QualityStaticItemView] = Field(default_factory=list)


class QualityStaticReportView(BaseModel):
    """分组静态结果。"""

    model_config = ConfigDict(extra="forbid")

    skill: QualitySkillGroupView = Field(default_factory=QualitySkillGroupView)
    operation: QualityOperationGroupView = Field(default_factory=QualityOperationGroupView)


class QualityEngineInfoView(BaseModel):
    """产出判定的引擎信息。"""

    model_config = ConfigDict(extra="forbid")

    kind: str = ""
    model: str = ""
    prompt_version: str = ""
    turns: int = 0
    tool_calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    duration_ms: int = 0


class QualityCoverageView(BaseModel):
    """覆盖声明：哪些组真跑过。"""

    model_config = ConfigDict(extra="forbid")

    skill: QualityGroupStatus = QualityGroupStatus.IMPLEMENTED
    operation: QualityGroupStatus = QualityGroupStatus.RESERVED


class QualityCheckHandleView(BaseModel):
    """``create`` 的出参。"""

    model_config = ConfigDict(extra="forbid")

    check_id: str
    state: QualityCheckState = QualityCheckState.QUEUED
    check_dir: str = ""


class QualityProgressView(BaseModel):
    """运行进度。"""

    model_config = ConfigDict(extra="forbid")

    items_total: int = 0
    items_done: int = 0
    current: str = ""


class QualityEngineProgressView(BaseModel):
    """运行中的引擎统计。"""

    model_config = ConfigDict(extra="forbid")

    turns: int = 0
    tool_calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    model: str = ""


class QualityErrorInfoView(BaseModel):
    """失败原因。"""

    model_config = ConfigDict(extra="forbid")

    code: str = ""
    detail: str = ""


class QualityCheckStatusView(BaseModel):
    """``status`` 的出参。"""

    model_config = ConfigDict(extra="forbid")

    check_id: str
    state: QualityCheckState
    progress: QualityProgressView = Field(default_factory=QualityProgressView)
    created_at: str = ""
    started_at: str | None = None
    finished_at: str | None = None
    owner_pid: int | None = None
    attempts: int = 0
    """被恢复重试过的次数（首次为 0）；用于观察崩溃恢复是否发生过。"""
    engine: QualityEngineProgressView = Field(default_factory=QualityEngineProgressView)
    error: QualityErrorInfoView | None = None


class QualityCheckReportView(BaseModel):
    """``result`` 的出参：与 ``report.yaml`` 同形状。"""

    model_config = ConfigDict(extra="forbid")

    check_id: str
    ability: str
    ability_version: str
    target_skill: str
    sha256: str
    skill_sha256: str
    coverage: QualityCoverageView = Field(default_factory=QualityCoverageView)
    engine: QualityEngineInfoView = Field(default_factory=QualityEngineInfoView)
    reproducible: bool = False
    static: QualityStaticReportView = Field(default_factory=QualityStaticReportView)
    unresolved: list[str] = Field(default_factory=list)
    verdict: QualityVerdict
    admissible_for_evolution: bool
    rules_version: str = ""
    """产出该报告时的判定规则版本；历史报告为空。"""


class QualityCheckSummaryView(BaseModel):
    """``list`` 的条目：编排方需要的元信息。"""

    model_config = ConfigDict(extra="forbid")

    check_id: str
    state: QualityCheckState
    package: str = ""
    ability: str = ""
    target_skill: str = ""
    project_id: str | None = None
    """归属 Project；``None`` 表示创建时没有指定（旧任务/无 Project 场景）。"""
    verdict: QualityVerdict | None = None
    created_at: str = ""
    finished_at: str | None = None
    error: str = ""
    attempts: int = 0
