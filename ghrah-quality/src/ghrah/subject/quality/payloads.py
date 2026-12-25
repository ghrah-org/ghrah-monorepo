# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""领域模型 → wire 视图。

HTTP 路由与 Kernel Provider 共用这一层，避免两处各写一份字段口径。
"""

from __future__ import annotations

from typing import Any

from ghrah.protocol.quality_control import (
    QualityCheckHandleView,
    QualityCheckReportView,
    QualityCheckStatusView,
    QualityCheckSummaryView,
)
from ghrah.subject.quality.models import (
    CheckReport,
    CheckStatus,
    CheckSummary,
    QualityCheckHandle,
)

__all__ = ["handle_payload", "report_payload", "status_payload", "summary_payload"]


def handle_payload(handle: QualityCheckHandle) -> dict[str, Any]:
    """句柄 → wire 视图。"""

    view = QualityCheckHandleView.model_validate(handle.model_dump())
    return view.model_dump(mode="json", by_alias=True)


def status_payload(current: CheckStatus) -> dict[str, Any]:
    """运行态 → wire 视图（``owner_host`` / ``heartbeat_at`` 是进程内部字段）。"""

    view = QualityCheckStatusView.model_validate(
        current.model_dump(exclude={"owner_host", "heartbeat_at"}),
    )
    return view.model_dump(mode="json", by_alias=True)


def summary_payload(summary: CheckSummary) -> dict[str, Any]:
    """列表摘要 → wire 视图（租约字段不出现在 wire 契约里）。"""

    view = QualityCheckSummaryView.model_validate(
        summary.model_dump(exclude={"owner_pid", "started_at", "heartbeat_at"}),
    )
    return view.model_dump(mode="json", by_alias=True)


def report_payload(report: CheckReport) -> dict[str, Any]:
    """报告 → wire 视图；``counts.pass`` 走别名，与 ``report.yaml`` 同形。"""

    view = QualityCheckReportView.model_validate(report.model_dump())
    return view.model_dump(mode="json", by_alias=True)
