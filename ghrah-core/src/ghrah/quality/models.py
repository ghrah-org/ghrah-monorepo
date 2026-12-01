# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""质量检查模块的数据模型。

四类事实各自独立成型，互不重叠：

- :class:`CheckTask` —— 一次检查的输入快照（Q0 产物，落盘后冻结）；
- :class:`CheckStatus` —— 运行态（可变，最后一个落盘的终态）；
- :class:`CheckReport` —— 判定结果（Q4 产物，落盘即不可变）；
- :class:`CheckSummary` —— 列表投影，只保留编排方需要的元信息。

``pass`` 是 Python 关键字，计数字段用 ``passed`` 承载、以别名 ``pass`` 对外，
使 YAML/JSON 里的形状与报告契约一致（``counts: {pass, warn, fail}``）。
"""

from __future__ import annotations

from datetime import UTC, datetime
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field

__all__ = [
    "AbilityRef",
    "Budget",
    "CheckReport",
    "CheckState",
    "CheckStatus",
    "CheckSummary",
    "CheckTask",
    "Coverage",
    "EngineInfo",
    "ErrorInfo",
    "GroupCounts",
    "GroupStatus",
    "ItemStatus",
    "Members",
    "OperationGroup",
    "Page",
    "Progress",
    "QualityCheckHandle",
    "ReservedItem",
    "Severity",
    "SkillGroup",
    "SkillRef",
    "StaticItem",
    "StaticReport",
    "Verdict",
    "utc_now",
]


def utc_now() -> str:
    """当前时刻的 RFC 3339 文本（UTC，秒级精度，``Z`` 结尾）。"""

    return datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


class CheckState(StrEnum):
    """检查任务的状态。

    ``pending`` 是"已创建、等用户点启动"：它没有租约，恢复扫描与 worker 都不会碰它，
    只有显式 ``start`` 才把它推进队列。

    ``invalid`` 不是状态机的一环：它是列表扫描对「崩溃残留目录」的只读投影，
    用来把"少了几个任务"变成可见事实。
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


class Severity(StrEnum):
    """问题严重级；只决定准入结论，不构成分数。"""

    HIGH = "high"
    WARN = "warn"
    INFO = "info"


class ItemStatus(StrEnum):
    """单个检查项的状态。``skip`` 表示"无法裁决"，不是"通过"。"""

    PASS = "pass"
    FAIL = "fail"
    SKIP = "skip"


class Verdict(StrEnum):
    """二值准入结论（三档，无加权总分）。"""

    PASS = "pass"
    PASS_WITH_WARN = "pass_with_warn"
    REJECT = "reject"


class GroupStatus(StrEnum):
    """检查组是否已实现。"""

    IMPLEMENTED = "implemented"
    RESERVED = "reserved"


class StaticItem(BaseModel):
    """一条静态检查结论。

    Attributes:
        id: 检查项编号（``S1``–``S7`` / ``O1``–``O4``）
        name: 检查项名称
        severity: 建议优先级（模型判定只作建议，不阻断准入）
        status: 结论
        detail: 一句话结论（非 pass 时写具体问题原因）
        location: 包内相对路径 + 行号；无结论时也要指向检查对象
        evidence: 命中的具体内容（凭证片段已脱敏）
        criterion: 检查点说明（这条检查到底看什么，来自 rubric）
        suggestion: 修复建议（非 pass 项才有；给出可执行动作）
    """

    model_config = ConfigDict(extra="forbid")

    id: str
    name: str
    severity: Severity
    status: ItemStatus
    detail: str = ""
    location: str = ""
    evidence: list[str] = Field(default_factory=list)
    criterion: str = ""
    suggestion: str = ""


class GroupCounts(BaseModel):
    """一组检查的计数。

    ``passed`` 以别名 ``pass`` 对外（关键字不能在 Python 里当字段名）。
    """

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    passed: int = Field(default=0, alias="pass")
    warn: int = 0
    fail: int = 0

    @classmethod
    def of(cls, items: list[StaticItem]) -> GroupCounts:
        """按 items 统计三档计数。"""

        counts = cls()
        for item in items:
            if item.status is ItemStatus.PASS:
                counts.passed += 1
            elif item.status is ItemStatus.SKIP:
                continue
            elif item.severity is Severity.WARN:
                counts.warn += 1
            else:
                counts.fail += 1
        return counts


class ReservedItem(BaseModel):
    """本版不实现、但必须显式声明的检查项。"""

    model_config = ConfigDict(extra="forbid")

    id: str
    reason: str


class SkillGroup(BaseModel):
    """skill 组检查结果；本组是当前唯一参与准入判定的组。"""

    model_config = ConfigDict(extra="forbid")

    counts: GroupCounts = Field(default_factory=GroupCounts)
    items: list[StaticItem] = Field(default_factory=list)
    reserved: list[ReservedItem] = Field(default_factory=list)


class OperationGroup(BaseModel):
    """operation 组检查结果；本版恒为预留。"""

    model_config = ConfigDict(extra="forbid")

    status: GroupStatus = GroupStatus.RESERVED
    items: list[StaticItem] = Field(default_factory=list)


class StaticReport(BaseModel):
    """Q1 / Q2 共用形状的静态结果。"""

    model_config = ConfigDict(extra="forbid")

    skill: SkillGroup = Field(default_factory=SkillGroup)
    operation: OperationGroup = Field(default_factory=OperationGroup)


class EngineInfo(BaseModel):
    """产出本次判定的引擎信息（可复现性声明的一部分）。"""

    model_config = ConfigDict(extra="forbid")

    kind: str = "agent"
    model: str = ""
    prompt_version: str = ""
    turns: int = 0
    tool_calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    duration_ms: int = 0


class Coverage(BaseModel):
    """覆盖声明：哪些组真跑过、哪些只是占位。"""

    model_config = ConfigDict(extra="forbid")

    skill: GroupStatus = GroupStatus.IMPLEMENTED
    operation: GroupStatus = GroupStatus.RESERVED


class AbilityRef(BaseModel):
    """被检查包的引用快照。"""

    model_config = ConfigDict(extra="forbid")

    full_name: str
    version: str
    sha256: str
    path: str


class SkillRef(BaseModel):
    """被检查成员（目标 skill）的快照。"""

    model_config = ConfigDict(extra="forbid")

    key: str
    sha256: str
    body: str
    references: list[str] = Field(default_factory=list)
    scripts: list[str] = Field(default_factory=list)
    assets: list[str] = Field(default_factory=list)


class Members(BaseModel):
    """包内成员清点。"""

    model_config = ConfigDict(extra="forbid")

    operations: list[str] = Field(default_factory=list)
    skills: list[str] = Field(default_factory=list)


class Budget(BaseModel):
    """一次检查的预算上限；超预算即失败，不产出半成品报告。"""

    model_config = ConfigDict(extra="forbid")

    max_turns: int = Field(default=12, ge=1)
    max_tool_calls: int = Field(default=40, ge=0)
    timeout_s: int = Field(default=300, ge=1)


class CheckTask(BaseModel):
    """Q0 装配产物：一次检查的全部输入事实。"""

    model_config = ConfigDict(extra="forbid")

    check_id: str
    created_at: str
    project_id: str | None = None
    """创建任务时所在的 Project；只做列表归属，不参与判定。"""
    ability: AbilityRef
    target_skill: str
    skill: SkillRef
    members: Members
    coverage: Coverage = Field(default_factory=Coverage)
    reserved: list[str] = Field(default_factory=list)
    model_endpoint: str | None = None
    budget: Budget = Field(default_factory=Budget)


class Progress(BaseModel):
    """运行进度；由引擎事件驱动，只增不减。"""

    model_config = ConfigDict(extra="forbid")

    items_total: int = 0
    items_done: int = 0
    current: str = ""


class ErrorInfo(BaseModel):
    """失败原因。"""

    model_config = ConfigDict(extra="forbid")

    code: str = ""
    detail: str = ""


class EngineProgress(BaseModel):
    """运行中的引擎统计（部分字段在结束时才完整）。"""

    model_config = ConfigDict(extra="forbid")

    turns: int = 0
    tool_calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    model: str = ""


class CheckStatus(BaseModel):
    """一次检查的运行态。

    ``heartbeat_at`` 是崩溃恢复的唯一依据：进程活着就定期刷新它，进程死了它就会
    变旧；调度方只按"心跳过旧"判定任务可被重新认领，不去猜测进程是否存活。
    """

    model_config = ConfigDict(extra="forbid")

    check_id: str
    state: CheckState
    progress: Progress = Field(default_factory=Progress)
    created_at: str = ""
    started_at: str | None = None
    finished_at: str | None = None
    owner_pid: int | None = None
    owner_host: str | None = None
    """持有者的主机名：同机才能用 pid 判死，跨机只能等心跳过期。"""
    heartbeat_at: str | None = None
    attempts: int = 0
    engine: EngineProgress = Field(default_factory=EngineProgress)
    error: ErrorInfo | None = None


class CheckReport(BaseModel):
    """Q4 产物：分组问题清单 + 覆盖声明 + 准入结论。

    ``reproducible=False`` 是事实声明：判定来自模型，重跑可能不同。下游不得把
    两份报告的 items 直接比较大小或做缓存命中，只能按 ``check_id`` 引用。
    """

    model_config = ConfigDict(extra="forbid")

    check_id: str
    ability: str
    ability_version: str
    target_skill: str
    sha256: str
    skill_sha256: str
    coverage: Coverage = Field(default_factory=Coverage)
    engine: EngineInfo = Field(default_factory=EngineInfo)
    reproducible: bool = False
    static: StaticReport = Field(default_factory=StaticReport)
    unresolved: list[str] = Field(default_factory=list)
    verdict: Verdict
    admissible_for_evolution: bool
    rules_version: str = ""
    """产出该报告时的判定规则版本；历史报告为空，读取时不做语义重算。"""


class CheckSummary(BaseModel):
    """列表投影：编排方需要的元信息，不含问题清单。"""

    model_config = ConfigDict(extra="forbid")

    check_id: str
    state: CheckState
    package: str = ""
    ability: str = ""
    target_skill: str = ""
    project_id: str | None = None
    verdict: Verdict | None = None
    created_at: str = ""
    finished_at: str | None = None
    error: str = ""
    owner_pid: int | None = None
    started_at: str | None = None
    heartbeat_at: str | None = None
    attempts: int = 0
    """投影要能判断"是不是本进程在跑"、以及"被重试过几次"。"""


class QualityCheckHandle(BaseModel):
    """``create`` 的出参。"""

    model_config = ConfigDict(extra="forbid")

    check_id: str
    state: CheckState = CheckState.QUEUED
    check_dir: str


class Page[T](BaseModel):
    """列表页（与 wire 契约的 ``Page`` 同形）。"""

    model_config = ConfigDict(extra="forbid")

    items: list[T] = Field(default_factory=list)
    next_cursor: str | None = None
    has_more: bool = False
