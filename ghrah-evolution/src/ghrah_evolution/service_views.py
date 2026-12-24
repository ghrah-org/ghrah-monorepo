# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""Evolution 任务详情、五阶段视图与列表摘要的纯组装逻辑。

本模块不访问任务库、不持有连接；所有 I/O 与可 monkeypatch 的依赖由
``EvolutionService`` 以参数传入，保证原有行为与接缝不变。
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from typing import Any


def _build_members(
    context: dict[str, Any],
    subtasks: list[Any],
    analysis: dict[str, Any] | None,
    synthesis: dict[str, Any] | None,
) -> list[dict[str, Any]]:
    """把 context/subtasks/analysis/synthesis 的成员视图合并成页面索引。"""
    subtask_by_key = {item.member_key: item for item in subtasks}
    analysis_by_key = {
        str(item.get("member_key")): item
        for item in (analysis or {}).get("members", [])
        if isinstance(item, dict)
    }
    synthesis_by_key = {
        str(item.get("member_key")): item
        for item in (synthesis or {}).get("members", [])
        if isinstance(item, dict)
    }
    ordered: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in context.get("members", []):
        if not isinstance(item, dict):
            continue
        key = str(item.get("key") or "")
        if not key or key in seen:
            continue
        seen.add(key)
        ordered.append(item)
    for key in subtask_by_key:
        if key not in seen:
            seen.add(key)
            ordered.append({"key": key})

    members: list[dict[str, Any]] = []
    for item in ordered:
        key = str(item.get("key"))
        subtask = subtask_by_key.get(key)
        analysis_item = analysis_by_key.get(key)
        synthesis_item = synthesis_by_key.get(key)
        records = (analysis_item or {}).get("records", [])
        rejected = (analysis_item or {}).get("rejected", [])
        changed_files = (synthesis_item or {}).get("changed_files", {})
        members.append(
            {
                "key": key,
                "type": str(
                    item.get("type") or (subtask.member_type if subtask is not None else "") or ""
                ),
                "member_sha256": item.get("member_sha256")
                or item.get("sha256")
                or (subtask.member_sha256 if subtask is not None else None),
                "subtask": (
                    {
                        "status": subtask.status,
                        "attempts": subtask.attempts,
                        "last_error": subtask.last_error,
                        "updated_at": subtask.updated_at,
                    }
                    if subtask is not None
                    else None
                ),
                "analysis": (
                    {
                        "status": analysis_item.get("status"),
                        "records": len(records) if isinstance(records, list) else 0,
                        "rejected": len(rejected) if isinstance(rejected, list) else 0,
                    }
                    if analysis_item is not None
                    else None
                ),
                "synthesis": (
                    {
                        "status": synthesis_item.get("status"),
                        "patches": len(synthesis_item.get("applied") or []),
                        "changed_files": (
                            len(changed_files) if isinstance(changed_files, dict) else 0
                        ),
                    }
                    if synthesis_item is not None
                    else None
                ),
            }
        )
    return members


def build_task_detail(
    bundle: Any,
    *,
    mode_default: str,
    job_running: bool,
    report_builder: Callable[..., Any],
) -> dict[str, Any]:
    """组装 ``EvolutionService.get`` 返回的任务详情字典。"""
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
    goal_records: list[dict[str, Any]] = []
    for item in (goal_report or {}).get("records", []):
        if not isinstance(item, dict):
            continue
        decision = item.get("decision") if isinstance(item.get("decision"), dict) else {}
        goal_records.append(
            {
                "traj_id": item.get("traj_id"),
                "relevant": decision.get("relevant"),
                "filter_status": item.get("filter_status"),
                "task_type": decision.get("task_type"),
                "confidence": decision.get("confidence"),
                "main_goal": decision.get("main_goal"),
                "rationale": decision.get("rationale"),
            }
        )
    mode = str((context.get("request") or {}).get("mode") or mode_default)
    decision = (evaluation or {}).get("decision") if isinstance(evaluation, dict) else None
    try:
        report = report_builder(
            task.task_id,
            context=context,
            ingest=ingest,
            analysis=analysis,
            synthesis=synthesis,
            aggregate=aggregate,
            evaluation=evaluation,
            adoption=adoption,
            mode=mode,
            status=task.status,
            decision=decision,
            error=task.error_detail,
        )
    except ValueError, TypeError:
        report = None
    run_result = None
    if task.status in {"done", "rejected", "failed"}:
        run_result = {
            "mode": mode,
            "status": task.status,
            "decision": decision,
            "finished_at": task.finished_at,
        }
    run_error = None
    if task.status == "failed":
        run_error = {
            "error": task.error_code,
            "message": task.error_detail,
        }
    return {
        "task_id": task.task_id,
        "status": task.status,
        "error_code": task.error_code,
        "ability": context.get("ability", {}),
        "created_at": task.created_at,
        "started_at": task.started_at,
        "result_version": task.result_version,
        "pool": context.get("pool", {}),
        "goal_report": goal_report,
        "goal_records": goal_records,
        "participation": ingest.get("participation", {}) if isinstance(ingest, dict) else {},
        "eval_split": ingest.get("eval_split", {}) if isinstance(ingest, dict) else {},
        "outcome_count": len(ingest.get("label_records", [])) if isinstance(ingest, dict) else 0,
        "subtasks": [
            {
                "member_key": item.member_key,
                "member_type": item.member_type,
                "status": item.status,
                "attempts": item.attempts,
                "last_error": item.last_error,
            }
            for item in bundle.subtasks
        ],
        "job": "running" if job_running else "idle",
        "run_result": run_result,
        "report": report,
        "run_error": run_error,
        "run_cancelled": (
            {"cancelled": True, "at": task.finished_at} if task.error_code == "cancelled" else None
        ),
        "adoption": adoption,
        "candidate": aggregate is not None and aggregate.get("status") == "ready",
        "candidate_files": [],
        "artifacts": [],
        "evaluation": evaluation,
        "decision": decision,
    }


def build_task_view(
    bundle: Any,
    *,
    mode_default: str,
    job_running: bool,
    report_builder: Callable[..., Any],
    members_builder: Callable[..., Any],
    stage_order: tuple[str, ...],
    active_statuses: frozenset[str],
    duration_ms: Callable[..., Any],
) -> dict[str, Any]:
    """组装 ``EvolutionService.get_view`` 返回的详情页全量视图（含 etag）。"""
    task = bundle.task
    context_record = bundle.context
    context = context_record.context
    stages = {item.stage: item for item in bundle.states}
    payloads = {name: item.payload for name, item in stages.items()}
    ingest = payloads.get("ingest") or {}
    analysis = payloads.get("analysis")
    synthesis = payloads.get("synthesis")
    aggregate = payloads.get("aggregate")
    evaluation = payloads.get("evaluation")
    adoption = (evaluation or {}).get("adoption") if isinstance(evaluation, dict) else None
    decision = (evaluation or {}).get("decision") if isinstance(evaluation, dict) else None
    mode = str((context.get("request") or {}).get("mode") or mode_default)
    stable_at = (
        task.finished_at
        or max((item.updated_at for item in bundle.states), default=None)
        or task.created_at
    )
    try:
        report = report_builder(
            task.task_id,
            context=context,
            ingest=ingest,
            analysis=analysis,
            synthesis=synthesis,
            aggregate=aggregate,
            evaluation=evaluation,
            adoption=adoption,
            mode=mode,
            status=task.status,
            decision=decision,
            error=task.error_detail,
            generated_at=stable_at,
        )
    except ValueError, TypeError:
        report = None

    stage_bytes = {name: item.payload_bytes for name, item in stages.items()}
    stage_total = sum(stage_bytes.values())

    digest = hashlib.sha256()
    digest.update(b"evolution.task-view/1")
    digest.update(f"{task.revision}".encode())
    digest.update(
        f"{context_record.schema_version}:{context_record.revision}:"
        f"{context_record.context_sha256}".encode()
    )
    for name in stage_order:
        item = stages.get(name)
        if item is None:
            continue
        digest.update(f"{name}:{item.revision}:{item.status}:{item.payload_sha256}".encode())
    etag = f'"sha256:{digest.hexdigest()}"'

    return {
        "schema_version": "evolution.task-view/1",
        "task": {
            "task_id": task.task_id,
            "status": task.status,
            "created_at": task.created_at,
            "started_at": task.started_at,
            "finished_at": task.finished_at,
            "duration_ms": duration_ms(task.started_at, task.finished_at),
            "running_since": task.running_since,
            "result_version": task.result_version,
            "error_code": task.error_code,
            "error_detail": task.error_detail,
            "revision": task.revision,
        },
        "context": context,
        "context_meta": {
            "schema_version": context_record.schema_version,
            "revision": context_record.revision,
            "sha256": context_record.context_sha256,
            "bytes": context_record.context_bytes,
            "created_at": context_record.created_at,
            "updated_at": context_record.updated_at,
        },
        "members": members_builder(context, bundle.subtasks, analysis, synthesis),
        "subtasks": [
            {
                "member_key": item.member_key,
                "member_type": item.member_type,
                "member_sha256": item.member_sha256,
                "status": item.status,
                "attempts": item.attempts,
                "last_error": item.last_error,
                "updated_at": item.updated_at,
            }
            for item in bundle.subtasks
        ],
        "stages": {
            name: {
                "stage": name,
                "status": item.status,
                "revision": item.revision,
                "schema_version": item.schema_version,
                "payload_sha256": item.payload_sha256,
                "created_at": item.created_at,
                "updated_at": item.updated_at,
                "payload_bytes": item.payload_bytes,
                "payload": item.payload,
            }
            for name, item in stages.items()
        },
        "stage_order": list(stage_order),
        "report": report,
        "storage": {
            "measure": "UTF-8 JSON bytes; excludes SQLite page overhead",
            "rows": {
                "tasks": 1,
                "task_context": 1,
                "subtasks": len(bundle.subtasks),
                "task_state": len(bundle.states),
            },
            "bytes": {
                "context": context_record.context_bytes,
                "stages": stage_bytes,
                "stage_total": stage_total,
                "context_plus_stages": context_record.context_bytes + stage_total,
            },
        },
        "capabilities": {
            "start": task.status in {"created", "queued"} and not job_running,
            "retry": task.status == "failed",
            "cancel": task.status in active_statuses,
            "adopt": decision == "adopt" and adoption is None,
            "rollback": bool(task.result_version),
            "refresh": True,
            "download_artifacts": False,
        },
        "etag": etag,
    }


def build_summary_page(
    rows: list[dict[str, Any]],
    *,
    limit: int,
    encode_cursor: Callable[[str, str], str],
    duration_ms: Callable[..., Any],
) -> dict[str, Any]:
    """把任务库摘要行裁剪为当前页，并派生 next_cursor 与毫秒时长。"""
    has_more = len(rows) > limit
    visible = rows[:limit]
    next_cursor = None
    if has_more and visible:
        last = visible[-1]
        next_cursor = encode_cursor(str(last["created_at"]), str(last["task_id"]))
    return {
        "items": [
            {
                "task_id": item["task_id"],
                "status": item["status"],
                "created_at": item["created_at"],
                "started_at": item["started_at"],
                "finished_at": item["finished_at"],
                "duration_ms": duration_ms(item["started_at"], item["finished_at"]),
                "result_version": item["result_version"],
                "error_code": item["error_code"],
                "ability": {
                    "full_name": item["ability_full_name"],
                    "version": item["ability_version"],
                },
                "subtask_count": item["subtask_count"],
                "stage_count": item["stage_count"],
                "decision": item["decision"],
                "payload_bytes": item["payload_bytes"],
            }
            for item in visible
        ],
        "next_cursor": next_cursor,
    }
