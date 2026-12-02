# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""确定性引擎：把固定结论灌进报告，用于测试与 CI。

CI 里没有模型可用，也不该为了一次断言去调模型；这个引擎让取证、归一化、判定、
落盘、状态机、列表这些**真正容易出错的逻辑**全部可确定性验证。
"""

from __future__ import annotations

from collections.abc import Iterable

from ghrah.subject.quality.engine.base import EngineEvent, EngineOutcome, EngineProgressCallback
from ghrah.subject.quality.facts import PackageFacts
from ghrah.subject.quality.models import Budget, CheckTask, EngineInfo, StaticItem

__all__ = ["FakeEngine"]


class FakeEngine:
    """回放预置检查项的引擎。

    Args:
        items: 要回放的检查项；按 ``id`` 覆盖 rubric 中的默认结论
        model: 写进报告的模型名（默认 ``fake``）
    """

    def __init__(self, items: Iterable[StaticItem], *, model: str = "fake") -> None:
        self._items = list(items)
        self._model = model

    async def run(
        self,
        *,
        task: CheckTask,
        facts: PackageFacts,
        budget: Budget,
        on_event: EngineProgressCallback | None = None,
    ) -> EngineOutcome:
        """直接返回预置结论，不触碰网络。"""

        if on_event is not None:
            on_event(EngineEvent(kind="submit", detail="fake engine", turns=0, tool_calls=0))
        return EngineOutcome(
            items=[item.model_copy(deep=True) for item in self._items],
            engine=EngineInfo(
                kind="fake",
                model=self._model,
                prompt_version="fake",
                turns=0,
                tool_calls=0,
            ),
        )
