# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""质量检查能力组的处理器：领域模型 → wire 视图。

映射放在这里而不是领域层：``ghrah.quality`` 不依赖 wire 契约，``ghrah.protocol``
也不依赖 Core，两边各自独立，适配只发生在这一个文件里。
"""

from __future__ import annotations

from ghrah.protocol.interface import Handler
from ghrah.protocol.quality_control import (
    QualityCheckHandleView,
    QualityCheckReportView,
    QualityCheckState,
    QualityCheckStatusView,
    QualityCheckSummaryView,
    QualityCoverageView,
    QualityEngineInfoView,
    QualityEngineProgressView,
    QualityErrorInfoView,
    QualityGroupCountsView,
    QualityGroupStatus,
    QualityItemSeverity,
    QualityItemStatus,
    QualityOperationGroupView,
    QualityProgressView,
    QualityReservedItemView,
    QualitySkillGroupView,
    QualityStaticItemView,
    QualityStaticReportView,
    QualityVerdict,
)
from ghrah.protocol.views.common import Page

from ghrah.core.api.interfaces import (
    AbilitiesQualityCreateRequest,
    AbilitiesQualityListRequest,
    AbilitiesQualityResultRequest,
    AbilitiesQualityStartRequest,
    AbilitiesQualityStatusRequest,
)
from ghrah.quality import QualityCheckService
from ghrah.quality.models import (
    Budget as DomainBudget,
)
from ghrah.quality.models import (
    CheckReport,
    CheckStatus,
    CheckSummary,
    GroupCounts,
    StaticItem,
)
from ghrah.quality.models import (
    Page as DomainPage,
)

__all__ = ["make_quality_handlers"]


def _counts_view(counts: GroupCounts) -> QualityGroupCountsView:
    """计数 → 视图（``pass`` 走别名）。"""

    return QualityGroupCountsView(passed=counts.passed, warn=counts.warn, fail=counts.fail)


def _item_view(item: StaticItem) -> QualityStaticItemView:
    """检查项 → 视图。"""

    return QualityStaticItemView(
        id=item.id,
        name=item.name,
        severity=QualityItemSeverity(str(item.severity)),
        status=QualityItemStatus(str(item.status)),
        detail=item.detail,
        location=item.location,
        evidence=list(item.evidence),
        criterion=item.criterion,
        suggestion=item.suggestion,
    )


def _status_view(status: CheckStatus) -> QualityCheckStatusView:
    """运行态 → 视图。"""

    return QualityCheckStatusView(
        check_id=status.check_id,
        state=QualityCheckState(str(status.state)),
        progress=QualityProgressView(
            items_total=status.progress.items_total,
            items_done=status.progress.items_done,
            current=status.progress.current,
        ),
        created_at=status.created_at,
        started_at=status.started_at,
        finished_at=status.finished_at,
        owner_pid=status.owner_pid,
        attempts=status.attempts,
        engine=QualityEngineProgressView(
            turns=status.engine.turns,
            tool_calls=status.engine.tool_calls,
            input_tokens=status.engine.input_tokens,
            output_tokens=status.engine.output_tokens,
            model=status.engine.model,
        ),
        error=(
            QualityErrorInfoView(code=status.error.code, detail=status.error.detail)
            if status.error is not None
            else None
        ),
    )


def _report_view(report: CheckReport) -> QualityCheckReportView:
    """报告 → 视图。"""

    skill = report.static.skill
    operation = report.static.operation
    return QualityCheckReportView(
        check_id=report.check_id,
        ability=report.ability,
        ability_version=report.ability_version,
        target_skill=report.target_skill,
        sha256=report.sha256,
        skill_sha256=report.skill_sha256,
        coverage=QualityCoverageView(
            skill=QualityGroupStatus(str(report.coverage.skill)),
            operation=QualityGroupStatus(str(report.coverage.operation)),
        ),
        engine=QualityEngineInfoView(
            kind=report.engine.kind,
            model=report.engine.model,
            prompt_version=report.engine.prompt_version,
            turns=report.engine.turns,
            tool_calls=report.engine.tool_calls,
            input_tokens=report.engine.input_tokens,
            output_tokens=report.engine.output_tokens,
            duration_ms=report.engine.duration_ms,
        ),
        reproducible=report.reproducible,
        static=QualityStaticReportView(
            skill=QualitySkillGroupView(
                counts=_counts_view(skill.counts),
                items=[_item_view(item) for item in skill.items],
                reserved=[
                    QualityReservedItemView(id=item.id, reason=item.reason)
                    for item in skill.reserved
                ],
            ),
            operation=QualityOperationGroupView(
                status=QualityGroupStatus(str(operation.status)),
                items=[_item_view(item) for item in operation.items],
            ),
        ),
        unresolved=list(report.unresolved),
        verdict=QualityVerdict(str(report.verdict)),
        admissible_for_evolution=report.admissible_for_evolution,
        rules_version=report.rules_version,
    )


def _summary_view(summary: CheckSummary) -> QualityCheckSummaryView:
    """列表摘要 → 视图。"""

    return QualityCheckSummaryView(
        check_id=summary.check_id,
        state=QualityCheckState(str(summary.state)),
        package=summary.package,
        ability=summary.ability,
        target_skill=summary.target_skill,
        project_id=summary.project_id,
        verdict=QualityVerdict(str(summary.verdict)) if summary.verdict is not None else None,
        created_at=summary.created_at,
        finished_at=summary.finished_at,
        error=summary.error,
        attempts=summary.attempts,
    )


def _list_view(page: DomainPage[CheckSummary]) -> Page[QualityCheckSummaryView]:
    """分页摘要 → 分页视图。"""

    return Page[QualityCheckSummaryView](
        items=[_summary_view(item) for item in page.items],
        next_cursor=page.next_cursor,
        has_more=page.has_more,
    )


def _budget(request: AbilitiesQualityCreateRequest) -> DomainBudget | None:
    """请求里的预算覆盖；三项都没给时返回 None。"""

    if request.max_turns is None and request.max_tool_calls is None and request.timeout_s is None:
        return None
    overrides: dict[str, int] = {}
    if request.max_turns is not None:
        overrides["max_turns"] = request.max_turns
    if request.max_tool_calls is not None:
        overrides["max_tool_calls"] = request.max_tool_calls
    if request.timeout_s is not None:
        overrides["timeout_s"] = request.timeout_s
    return DomainBudget(**overrides)


def make_quality_handlers(service: QualityCheckService) -> dict[str, Handler]:
    """构造质量检查能力组的处理器。

    Args:
        service: 质量检查服务实例（由装配层持有，保证后台任务生命周期）

    Returns:
        能力名到处理器的映射
    """

    async def quality_create(request: AbilitiesQualityCreateRequest) -> QualityCheckHandleView:
        """创建一次质量检查任务（``auto_start=False`` 时只入库，等 ``quality_start``）。"""
        handle = await service.create(
            root=request.root,
            package=request.package,
            skill=request.skill,
            project_id=request.project_id,
            model_endpoint=request.model_endpoint,
            budget=_budget(request),
            auto_start=request.auto_start,
        )
        return QualityCheckHandleView(
            check_id=handle.check_id,
            state=QualityCheckState(str(handle.state)),
            check_dir=handle.check_dir,
        )

    async def quality_status(request: AbilitiesQualityStatusRequest) -> QualityCheckStatusView:
        """查询任务状态。"""
        return _status_view(await service.status(root=request.root, check_id=request.check_id))

    async def quality_result(request: AbilitiesQualityResultRequest) -> QualityCheckReportView:
        """读取准入报告。"""
        return _report_view(await service.result(root=request.root, check_id=request.check_id))

    async def quality_list(
        request: AbilitiesQualityListRequest,
    ) -> Page[QualityCheckSummaryView]:
        """列出根下的检查任务。"""
        page = await service.list(
            root=request.root,
            limit=request.limit,
            cursor=request.cursor,
            project_id=request.project_id,
        )
        return _list_view(page)

    async def quality_start(request: AbilitiesQualityStartRequest) -> QualityCheckStatusView:
        """启动一条待启动（或被中断）的任务。"""
        status = await service.start(root=request.root, check_id=request.check_id)
        return _status_view(status)

    return {
        "abilities.quality_create": quality_create,
        "abilities.quality_status": quality_status,
        "abilities.quality_result": quality_result,
        "abilities.quality_list": quality_list,
        "abilities.quality_start": quality_start,
    }
