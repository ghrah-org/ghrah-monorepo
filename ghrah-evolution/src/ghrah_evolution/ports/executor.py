# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""任务流水线执行端口。"""

from __future__ import annotations

import threading
from dataclasses import dataclass
from typing import Protocol

from ghrah_evolution.ports.model_endpoints import ResolvedModelEndpoint

__all__ = ["PipelineOutcome", "PipelineRunner"]


@dataclass(frozen=True, slots=True)
class PipelineOutcome:
    """一次流水线执行结束时的状态与决策摘要。"""

    status: str
    decision: str | None = None


class PipelineRunner(Protocol):
    """同步执行一条任务流水线的端口；由执行器在工作线程中调用。"""

    def run(
        self,
        task_id: str,
        *,
        mode: str,
        target: ResolvedModelEndpoint,
        cancel_event: threading.Event,
    ) -> PipelineOutcome:
        """执行任务，直到结束或观察到取消信号。"""
