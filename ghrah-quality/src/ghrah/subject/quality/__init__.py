# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""Ability 质量检查（L0 静态准入）。

对外只有 :class:`QualityCheckService` 一个入口，五个动作：

- ``create`` 创建检查任务，立刻返回 ``check_id``；
- ``status`` 查询任务状态；
- ``result`` 读取准入报告；
- ``list`` 列出根下全部任务；
- ``recover`` 显式触发一次崩溃恢复（任务库首次被访问时也会自动做）。

任务与取证快照持久化在 ``<root>/quality.db``：进程崩溃不会丢任务，下一次访问
同一个 root 会按心跳认领遗留任务继续跑。磁盘上的 ``<check_id>/report.yaml``
只是可重建的导出物，权威在任务库。

边界：本模块只做**包内静态判定**，不读轨迹、不产出运行期结论、不产出分数。
可断言性评估与 L1–L4 判定归自进化模块。

判定引擎是 agentic 的（模型读包、给结论），因此报告显式声明
``reproducible: false`` 与 ``engine`` 段；下游只能按 ``check_id`` 引用报告，
不得把两份报告的结论当作可比数值。
"""

from __future__ import annotations

from ghrah.subject.quality.config import QualityHttpConfig
from ghrah.subject.quality.engine.base import CheckEngine, EngineEvent, EngineOutcome
from ghrah.subject.quality.engine.fake import FakeEngine
from ghrah.subject.quality.errors import (
    QualityBudgetExceededError,
    QualityCheckError,
    QualityEngineError,
    QualityInputError,
    QualityNotFoundError,
    QualityNotReadyError,
    QualityReportError,
    QualityRequestError,
    QualityUnavailableError,
)
from ghrah.subject.quality.models import (
    Budget,
    CheckReport,
    CheckState,
    CheckStatus,
    CheckSummary,
    CheckTask,
    GroupCounts,
    ItemStatus,
    Page,
    QualityCheckHandle,
    Severity,
    StaticItem,
    Verdict,
)
from ghrah.subject.quality.router import create_router
from ghrah.subject.quality.service import (
    QualityCheckService,
    QualityCheckSettings,
    discover_tool_capable_endpoints,
)

__all__ = [
    "Budget",
    "CheckEngine",
    "CheckReport",
    "CheckState",
    "CheckStatus",
    "CheckSummary",
    "CheckTask",
    "EngineEvent",
    "EngineOutcome",
    "FakeEngine",
    "GroupCounts",
    "ItemStatus",
    "Page",
    "QualityBudgetExceededError",
    "QualityCheckError",
    "QualityCheckHandle",
    "QualityCheckService",
    "QualityCheckSettings",
    "QualityEngineError",
    "QualityInputError",
    "QualityNotFoundError",
    "QualityNotReadyError",
    "QualityReportError",
    "QualityRequestError",
    "QualityUnavailableError",
    "Severity",
    "StaticItem",
    "Verdict",
    "discover_tool_capable_endpoints",
    "QualityHttpConfig",
    "create_router",
]
