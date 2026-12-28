# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""任务详情、五阶段视图与列表摘要的纯 VO 组装逻辑。

本模块不访问任务库、不持有连接：输入是已经读出的任务聚合记录，
输出是冻结的 VO 对象（字段与线上 JSON 一一对应）。
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from dataclasses import dataclass

from ghrah_evolution.core.domain.models import TaskBundle
from ghrah_evolution.entity.constants import ACTIVE_STATUSES, STAGE_ORDER
from ghrah_evolution.entity.results import (
    CapabilitiesVO,
    ContextMetaVO,
    GoalRecordVO,
    RunCancelledVO,
    RunErrorVO,
    RunResultVO,
    StageBytesVO,
    StagesVO,
    StorageBytesVO,
    StorageRowsVO,
    StorageVO,
    TaskAbilityVO,
    TaskDetailSubtaskVO,
    TaskDetailVO,
    TaskSummaryPageVO,
    TaskSummaryVO,
    TaskViewGetVO,
    TaskViewTaskVO,
    ViewSubtaskVO,
)
from ghrah_evolution.entity.values import UNSET, object_value
from ghrah_evolution.entity.view_helpers import (
    _DURATION,
    _build_members,
    _build_report,
    _scalar,
    _stage_states,
)

__all__ = [
    "TaskSummaryRow",
    "build_summary_page",
    "build_task_detail",
    "build_task_view",
]


@dataclass(frozen=True, slots=True)
class TaskSummaryRow:
    """任务库聚合查询返回的一行摘要（适配器已对象化）。"""

    task_id: str
    status: str
    created_at: str
    started_at: str | None
    finished_at: str | None
    result_version: str | None
    error_code: str | None
    ability_full_name: str | None
    ability_version: str | None
    subtask_count: int
    stage_count: int
    decision: str | None
    payload_bytes: int


def build_task_detail(
    bundle: TaskBundle,
    *,
    mode_default: str,
    job_running: bool,
    duration_ms: _DURATION,
) -> TaskDetailVO:
    """组装 ``task_get`` / ``tasks_create`` 返回的任务详情 VO。"""
    task = bundle.task
    context = bundle.context.context
    states = {item.stage: item.payload for item in bundle.states}
    ingest = states.get("ingest") or {}
    analysis = states.get("analysis")
    synthesis = states.get("synthesis")
    aggregate = states.get("aggregate")
    evaluation = states.get("evaluation")
    adoption = (evaluation or {}).get("adoption") if isinstance(evaluation, dict) else None
    goal_report = ingest.get("goal_report") if isinstance(ingest, dict) else {}
    goal_records: list[GoalRecordVO] = []
    for item in (goal_report or {}).get("records", []):
        if not isinstance(item, dict):
            continue
        decision_item = item.get("decision") if isinstance(item.get("decision"), dict) else {}
        goal_records.append(
            GoalRecordVO(
                traj_id=_scalar(item.get("traj_id")),
                relevant=_scalar(decision_item.get("relevant")),
                filter_status=_scalar(item.get("filter_status")),
                task_type=_scalar(decision_item.get("task_type")),
                confidence=_scalar(decision_item.get("confidence")),
                main_goal=_scalar(decision_item.get("main_goal")),
                rationale=_scalar(decision_item.get("rationale")),
            )
        )
    request = context.get("request")
    mode = (
        str((request or {}).get("mode") or mode_default)
        if isinstance(request, dict)
        else mode_default
    )
    decision = (evaluation or {}).get("decision") if isinstance(evaluation, dict) else None
    report = _build_report(
        task,
        context=context,
        ingest=ingest,
        analysis=analysis,
        synthesis=synthesis,
        aggregate=aggregate,
        evaluation=evaluation,
        adoption=adoption,
        mode=mode,
        decision=decision,
    )
    run_result = None
    if task.status in {"done", "rejected", "failed"}:
        run_result = RunResultVO(
            mode=mode,
            status=task.status,
            decision=_scalar(decision),
            finished_at=task.finished_at,
        )
    run_error = None
    if task.status == "failed":
        run_error = RunErrorVO(error=task.error_code, message=task.error_detail)
    return TaskDetailVO(
        task_id=task.task_id,
        status=task.status,
        error_code=task.error_code,
        ability=object_value(context.get("ability", {})),
        created_at=task.created_at,
        started_at=task.started_at,
        result_version=task.result_version,
        pool=object_value(context.get("pool", {})),
        goal_report=object_value(goal_report),
        goal_records=tuple(goal_records),
        participation=object_value(
            ingest.get("participation", {}) if isinstance(ingest, dict) else {}
        ),
        eval_split=object_value(ingest.get("eval_split", {}) if isinstance(ingest, dict) else {}),
        outcome_count=len(ingest.get("label_records", [])) if isinstance(ingest, dict) else 0,
        subtasks=tuple(
            TaskDetailSubtaskVO(
                member_key=item.member_key,
                member_type=item.member_type,
                status=item.status,
                attempts=item.attempts,
                last_error=item.last_error,
            )
            for item in bundle.subtasks
        ),
        job="running" if job_running else "idle",
        run_result=run_result,
        report=object_value(report) if report is not None else None,
        run_error=run_error,
        run_cancelled=(
            RunCancelledVO(cancelled=True, at=task.finished_at)
            if task.error_code == "cancelled"
            else None
        ),
        adoption=object_value(adoption) if adoption is not None else None,
        candidate=aggregate is not None and aggregate.get("status") == "ready",
        candidate_files=(),
        artifacts=(),
        evaluation=object_value(evaluation) if evaluation is not None else None,
        decision=str(decision) if decision is not None else None,
    )


def build_task_view(
    bundle: TaskBundle,
    *,
    mode_default: str,
    job_running: bool,
    duration_ms: _DURATION,
) -> TaskViewGetVO:
    """组装 ``task_view_get`` 返回的详情页全量视图 VO（含 etag）。"""
    task = bundle.task
    context_record = bundle.context
    context = context_record.context
    by_name, _ordered = _stage_states(bundle)
    # 视图组装（成员索引、报告派生）读取原始 JSON 字典；发给 wire 的 VO 才转为对象树。
    payloads = {item.stage: item.payload for item in bundle.states}
    ingest = payloads.get("ingest") or {}
    analysis = payloads.get("analysis")
    synthesis = payloads.get("synthesis")
    aggregate = payloads.get("aggregate")
    evaluation = payloads.get("evaluation")
    adoption = (evaluation or {}).get("adoption") if isinstance(evaluation, dict) else None
    decision = (evaluation or {}).get("decision") if isinstance(evaluation, dict) else None
    request = context.get("request")
    mode = (
        str((request or {}).get("mode") or mode_default)
        if isinstance(request, dict)
        else mode_default
    )
    stable_at = (
        task.finished_at
        or max((item.updated_at for item in bundle.states), default=None)
        or task.created_at
    )
    report = _build_report(
        task,
        context=context,
        ingest=ingest,
        analysis=analysis,
        synthesis=synthesis,
        aggregate=aggregate,
        evaluation=evaluation,
        adoption=adoption,
        mode=mode,
        decision=decision,
        generated_at=stable_at,
    )

    stage_bytes = {name: item.payload_bytes for name, item in by_name.items()}
    stage_total = sum(stage_bytes.values())
    digest = hashlib.sha256()
    digest.update(b"evolution.task-view/1")
    digest.update(f"{task.revision}".encode())
    digest.update(
        f"{context_record.schema_version}:{context_record.revision}:"
        f"{context_record.context_sha256}".encode()
    )
    for name in STAGE_ORDER:
        item = by_name.get(name)
        if item is None:
            continue
        digest.update(f"{name}:{item.revision}:{item.status}:{item.payload_sha256}".encode())
    etag = f'"sha256:{digest.hexdigest()}"'

    stages_vo = StagesVO(
        ingest=by_name.get("ingest", UNSET),
        analysis=by_name.get("analysis", UNSET),
        synthesis=by_name.get("synthesis", UNSET),
        aggregate=by_name.get("aggregate", UNSET),
        evaluation=by_name.get("evaluation", UNSET),
    )
    bytes_vo = StageBytesVO(
        ingest=stage_bytes.get("ingest", UNSET),
        analysis=stage_bytes.get("analysis", UNSET),
        synthesis=stage_bytes.get("synthesis", UNSET),
        aggregate=stage_bytes.get("aggregate", UNSET),
        evaluation=stage_bytes.get("evaluation", UNSET),
    )
    return TaskViewGetVO(
        schema_version="evolution.task-view/1",
        task=TaskViewTaskVO(
            task_id=task.task_id,
            status=task.status,
            created_at=task.created_at,
            started_at=task.started_at,
            finished_at=task.finished_at,
            duration_ms=duration_ms(task.started_at, task.finished_at),
            running_since=task.running_since,
            result_version=task.result_version,
            error_code=task.error_code,
            error_detail=task.error_detail,
            revision=task.revision,
        ),
        context=object_value(context),
        context_meta=ContextMetaVO(
            schema_version=context_record.schema_version,
            revision=context_record.revision,
            sha256=context_record.context_sha256,
            bytes=context_record.context_bytes,
            created_at=context_record.created_at,
            updated_at=context_record.updated_at,
        ),
        members=_build_members(context, bundle.subtasks, analysis, synthesis),
        subtasks=tuple(
            ViewSubtaskVO(
                member_key=item.member_key,
                member_type=item.member_type,
                member_sha256=item.member_sha256,
                status=item.status,
                attempts=item.attempts,
                last_error=item.last_error,
                updated_at=item.updated_at,
            )
            for item in bundle.subtasks
        ),
        stages=stages_vo,
        stage_order=tuple(STAGE_ORDER),
        report=object_value(report) if report is not None else None,
        storage=StorageVO(
            measure="UTF-8 JSON bytes; excludes SQLite page overhead",
            rows=StorageRowsVO(
                tasks=1,
                task_context=1,
                subtasks=len(bundle.subtasks),
                task_state=len(bundle.states),
            ),
            bytes=StorageBytesVO(
                context=context_record.context_bytes,
                stages=bytes_vo,
                stage_total=stage_total,
                context_plus_stages=context_record.context_bytes + stage_total,
            ),
        ),
        capabilities=CapabilitiesVO(
            start=task.status in {"created", "queued"} and not job_running,
            retry=task.status == "failed",
            cancel=task.status in ACTIVE_STATUSES,
            adopt=decision == "adopt" and adoption is None,
            rollback=bool(task.result_version),
            refresh=True,
            download_artifacts=False,
        ),
        etag=etag,
    )


def build_summary_page(
    rows: tuple[TaskSummaryRow, ...],
    *,
    limit: int,
    encode_cursor: Callable[[str, str], str],
    duration_ms: _DURATION,
) -> TaskSummaryPageVO:
    """把任务库摘要行裁剪为当前页，并派生 next_cursor 与毫秒时长。"""
    has_more = len(rows) > limit
    visible = rows[:limit]
    next_cursor = None
    if has_more and visible:
        last = visible[-1]
        next_cursor = encode_cursor(str(last.created_at), str(last.task_id))
    return TaskSummaryPageVO(
        items=tuple(
            TaskSummaryVO(
                task_id=row.task_id,
                status=row.status,
                created_at=row.created_at,
                started_at=row.started_at,
                finished_at=row.finished_at,
                duration_ms=duration_ms(row.started_at, row.finished_at),
                result_version=row.result_version,
                error_code=row.error_code,
                ability=TaskAbilityVO(full_name=row.ability_full_name, version=row.ability_version),
                subtask_count=row.subtask_count,
                stage_count=row.stage_count,
                decision=row.decision,
                payload_bytes=row.payload_bytes,
            )
            for row in visible
        ),
        next_cursor=next_cursor,
    )
