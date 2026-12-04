# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""检查引擎的接缝。

引擎是**唯一**可替换的部分：真实的 agent 引擎调用模型，测试与 CI 用
:class:`~ghrah.subject.quality.engine.fake.FakeEngine` 注入固定结论。除引擎外的一切
（取证、报告形状、判定规则、落盘、状态机）都与模型无关，因此可以确定性测试。

这条接缝存在的唯一理由：把"判定内容不确定"关在一个边界内，不让它扩散到
契约、状态机与下游。
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol

from pydantic import BaseModel, ConfigDict, Field

from ghrah.subject.quality.facts import PackageFacts
from ghrah.subject.quality.models import Budget, CheckTask, EngineInfo, StaticItem

__all__ = ["CheckEngine", "EngineEvent", "EngineOutcome", "EngineProgressCallback"]


@dataclass(frozen=True, slots=True)
class EngineEvent:
    """引擎在运行中上报的进度事件。

    Attributes:
        kind: ``turn`` / ``tool`` / ``submit``
        detail: 人可读摘要（如 ``read_file skills/x/SKILL.md``）
        turns: 已用轮次
        tool_calls: 已用工具调用次数
    """

    kind: str
    detail: str = ""
    turns: int = 0
    tool_calls: int = 0


type EngineProgressCallback = Callable[[EngineEvent], None]
"""进度回调：由 runner 注入，负责把进度写进状态文件。"""


class EngineOutcome(BaseModel):
    """引擎的产出：检查项 + 引擎信息。"""

    model_config = ConfigDict(extra="forbid")

    items: list[StaticItem] = Field(default_factory=list)
    engine: EngineInfo = Field(default_factory=EngineInfo)


class CheckEngine(Protocol):
    """一次检查的判定引擎。"""

    async def run(
        self,
        *,
        task: CheckTask,
        facts: PackageFacts,
        budget: Budget,
        on_event: EngineProgressCallback | None = None,
    ) -> EngineOutcome:
        """跑一次检查并交回检查项。

        Raises:
            QualityBudgetExceededError: 超出轮次 / 工具调用 / 耗时预算
            QualityEngineError: 模型调用失败或没有产出可用结论
        """
        ...
