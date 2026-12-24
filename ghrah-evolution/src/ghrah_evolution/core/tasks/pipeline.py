# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""端到端算法编排：ingest → analysis → synthesis → aggregate → evaluation。

正常路径只在内存里传递阶段对象；``task_state`` 只负责持久化、查询与恢复。
候选包只在 aggregate 阶段临时物化，evaluation 结束或安装完成后立即清理。
"""

from __future__ import annotations

import logging
import shutil
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ghrah_evolution.core.domain.errors import TaskStateError
from ghrah_evolution.core.domain.models import (
    GoalFilterReport,
    Label,
    SessionTrajectory,
)
from ghrah_evolution.core.domain.ports import (
    ClusterJudge,
    GoalJudge,
    LabelJudge,
    MemberJudge,
    PatchJudge,
    PatchReducer,
    ReplayJudge,
)
from ghrah_evolution.core.members.analysis import run_analysis_stage
from ghrah_evolution.core.patches.synthesis import (
    load_member_files,
    run_synthesis_stage,
)
from ghrah_evolution.core.progress import progress
from ghrah_evolution.core.release.adoption import install_package
from ghrah_evolution.core.release.aggregate import build_release_stage
from ghrah_evolution.core.release.evaluation import evaluate_package
from ghrah_evolution.core.tasks.report import build_report_from_states
from ghrah_evolution.core.tasks.service import run_task
from ghrah_evolution.core.tasks.store import TaskStore

logger = logging.getLogger(__name__)

_INGEST_STATUS_ZH = {"ok": "成功", "rejected": "拒绝"}
_AGGREGATE_STATUS_ZH = {"ready": "候选", "no_patch": "无补丁"}
_DECISION_ZH = {"adopt": "采纳", "reject": "拒绝", "manual_review": "人工复核"}

__all__ = ["run_task_end_to_end"]


def _display(value: object, labels: dict[str, str]) -> str:
    """日志里同时保留中文含义和原始枚举，方便人读也方便对照报告。"""
    text = str(value)
    return f"{labels[text]}({text})" if text in labels else text


def _slim_goal_report(report: GoalFilterReport) -> dict[str, Any]:
    """只保留下游需要的 P0 汇总，不把轨迹正文写进数据库。"""
    records = [
        {
            "traj_id": record.trajectory.traj_id,
            "filter_status": record.filter_status,
            "decision": asdict(record.decision),
        }
        for record in report.records
    ]
    return {
        "status": report.status,
        "error_code": report.error_code,
        "excluded_ratio": report.excluded_ratio,
        "threshold": report.threshold,
        "total": len(records),
        "included_count": len(report.included),
        "excluded_count": len(report.excluded),
        "needs_review_count": len(report.needs_review),
        "records": records,
    }


def _ingest_payload(result: dict[str, Any]) -> dict[str, Any]:
    """把 ingest 的内存结果压成一份可入库 JSON。"""
    goal_report = result.get("goal_report")
    labels: dict[str, Any] = {}
    for traj_id, label in (result.get("labels") or {}).items():
        labels[str(traj_id)] = asdict(label)
    payload = {
        "schema_version": 2,
        "status": str(result.get("status") or "rejected"),
        "goal_report": _slim_goal_report(goal_report) if goal_report is not None else {},
        "labels": labels,
        "label_records": [
            {"traj_id": str(record.trajectory.traj_id), "label": asdict(record.label)}
            for record in result.get("label_records") or []
        ],
        "participation": result.get("participation") or {},
        "eval_split": result.get("eval_split") or {},
    }
    participation = payload["participation"]
    summary = participation.get("summary") if isinstance(participation, Mapping) else {}
    payload["summary"] = {
        "trajectories": payload["goal_report"].get("total", 0),
        "included": payload["goal_report"].get("included_count", 0),
        "excluded": payload["goal_report"].get("excluded_count", 0),
        "needs_review": payload["goal_report"].get("needs_review_count", 0),
        "participating": int((summary or {}).get("participating") or 0),
        "evolvable": int((summary or {}).get("evolvable") or 0),
    }
    return payload


def _labels_from_payload(payload: Mapping[str, Any]) -> dict[str, Label]:
    labels: dict[str, Label] = {}
    for traj_id, item in (payload.get("labels") or {}).items():
        if isinstance(item, Mapping):
            labels[str(traj_id)] = Label(
                status=str(item.get("status") or "unknown"),
                basis=str(item.get("basis") or "attestation"),
                confidence=str(item.get("confidence") or "low"),
                failure_mode=(
                    str(item["failure_mode"]) if item.get("failure_mode") is not None else None
                ),
                state=str(item.get("state") or "provisional"),
                conflict=bool(item.get("conflict", False)),
                evidence=tuple(item.get("evidence") or ()),
            )
    return labels


def _synthesis_members(
    task_id: str,
    *,
    context: Mapping[str, Any],
    analysis: Mapping[str, Any],
    judge: PatchJudge,
    cluster_judge: ClusterJudge | None,
    reducer: PatchReducer | None,
) -> dict[str, Any]:
    base_root = Path(str(context["ability"]["package_root"]))
    members: list[dict[str, Any]] = []
    succeeded = [
        item
        for item in analysis.get("members", [])
        if isinstance(item, Mapping) and item.get("status") == "succeeded"
    ]
    for item in progress(succeeded, desc="补丁合成", total=len(succeeded), unit="个成员"):
        key = str(item["member_key"])
        member_root = base_root / "skills" / key
        base_files = load_member_files(member_root)
        payload = run_synthesis_stage(
            key,
            item.get("records") or [],
            task_id=task_id,
            base_files=base_files,
            member_text=str(base_files.get("SKILL.md", ""))[:12000],
            judge=judge,
            cluster_judge=cluster_judge,
            reducer=reducer,
        )
        members.append(payload)
    return {
        "schema_version": 2,
        "members": members,
        "summary": {
            "members": len(members),
            "patches": sum(int(item.get("patch_changes") or 0) for item in members),
        },
    }


def run_task_end_to_end(
    task_id: str,
    *,
    root: str | Path,
    goal_judge: GoalJudge,
    member_judge: MemberJudge,
    patch_judge: PatchJudge,
    label_judge: LabelJudge | None = None,
    cluster_judge: ClusterJudge | None = None,
    patch_reducer: PatchReducer | None = None,
    trajectories: Sequence[SessionTrajectory] | None = None,
    now: str | None = None,
    replay: ReplayJudge | None = None,
    install_root: str | Path | None = None,
    should_cancel: Callable[[], bool] | None = None,
    auto_adopt: bool = False,
    mode: str = "full",
) -> dict[str, Any]:
    """跑完整算法流程；返回各阶段结果与最终 decision。

    ``trajectories`` 可选；不传时从 context 的来源快照重建。
    """
    if should_cancel is not None and should_cancel():
        raise TaskStateError("任务已取消")
    with TaskStore(Path(root) / "evolution.db") as store:
        context = store.get_context(task_id).context
        if mode not in {"full", "ingest"}:
            raise TaskStateError(f"未知运行模式: {mode}")

        def finish_time() -> str:
            return now or datetime.now(UTC).isoformat()

        logger.info("[evolution:%s] 阶段 1/5 数据接入开始", task_id)
        ingest = run_task(
            task_id,
            out_root=root,
            judge=goal_judge,
            label_judge=label_judge,
            trajectories=trajectories,
            now=now,
        )
        ingest_state = _ingest_payload(ingest)
        store.record_stage(task_id, "ingest", ingest_state)
        goal_report = ingest.get("goal_report")
        logger.info(
            "[evolution:%s] 阶段 1/5 数据接入完成 状态=%s 候选=%s 纳入=%s 排除=%s 待复核=%s",
            task_id,
            _display(ingest.get("status"), _INGEST_STATUS_ZH),
            goal_report.total if goal_report is not None else None,
            len(goal_report.included) if goal_report is not None else None,
            len(goal_report.excluded) if goal_report is not None else None,
            len(goal_report.needs_review) if goal_report is not None else None,
        )
        report = build_report_from_states(
            task_id,
            context=context,
            ingest=ingest_state,
            analysis=None,
            synthesis=None,
            aggregate=None,
            evaluation=None,
            mode=mode,
            status="rejected",
            decision="rejected",
        )
        if ingest.get("status") == "rejected":
            store.update_task(task_id, status="rejected", finished_at=finish_time())
            return {
                "task_id": task_id,
                "status": "rejected",
                "ingest": ingest,
                "report": report,
            }
        if mode == "ingest":
            store.update_task(task_id, status="done", finished_at=finish_time())
            return {
                "task_id": task_id,
                "status": "done",
                "ingest": ingest,
                "report": report,
            }
        if should_cancel is not None and should_cancel():
            raise TaskStateError("任务已取消")

        logger.info("[evolution:%s] 阶段 2/5 成员分析开始", task_id)
        store.update_task(task_id, status="analyzing")
        store.begin_stage(task_id, "analysis")
        analysis = run_analysis_stage(
            task_id,
            context=context,
            trajectories=ingest["trajectories"],
            labels=ingest["labels"],
            participation=ingest["participation"],
            judge=member_judge,
            store=store,
            now=now,
        )
        store.record_stage(task_id, "analysis", analysis)
        logger.info(
            "[evolution:%s] 阶段 2/5 成员分析完成 成员数=%s 记录数=%s",
            task_id,
            len(analysis["members"]),
            int(analysis["summary"]["records"]),
        )
        if should_cancel is not None and should_cancel():
            raise TaskStateError("任务已取消")

        logger.info("[evolution:%s] 阶段 3/5 补丁合成开始", task_id)
        synthesis = _synthesis_members(
            task_id,
            context=context,
            analysis=analysis,
            judge=patch_judge,
            cluster_judge=cluster_judge,
            reducer=patch_reducer,
        )
        store.record_stage(task_id, "synthesis", synthesis)
        logger.info(
            "[evolution:%s] 阶段 3/5 补丁合成完成 补丁数=%s",
            task_id,
            int(synthesis["summary"]["patches"]),
        )
        if should_cancel is not None and should_cancel():
            raise TaskStateError("任务已取消")

        logger.info("[evolution:%s] 阶段 4/5 候选聚合开始", task_id)
        store.update_task(task_id, status="aggregating")
        store.begin_stage(task_id, "aggregate")
        aggregate, package = build_release_stage(
            task_id,
            context=context,
            synthesis=synthesis,
        )
        store.record_stage(task_id, "aggregate", aggregate)
        logger.info(
            "[evolution:%s] 阶段 4/5 候选聚合完成 状态=%s",
            task_id,
            _display(aggregate.get("status"), _AGGREGATE_STATUS_ZH),
        )
        if aggregate.get("status") == "no_patch":
            store.update_task(
                task_id,
                status="rejected",
                error_code="no_patch",
                finished_at=finish_time(),
            )
            report = build_report_from_states(
                task_id,
                context=context,
                ingest=ingest_state,
                analysis=analysis,
                synthesis=synthesis,
                aggregate=aggregate,
                evaluation=None,
                mode=mode,
                status="rejected",
                decision="no_patch",
            )
            return {
                "task_id": task_id,
                "status": "no_patch",
                "ingest": ingest,
                "analysis": analysis,
                "synthesis": synthesis,
                "aggregate": aggregate,
                "report": report,
            }
        if package is None:
            raise TaskStateError("候选包未生成")
        if should_cancel is not None and should_cancel():
            raise TaskStateError("任务已取消")

        logger.info("[evolution:%s] 阶段 5/5 评测开始", task_id)
        store.update_task(task_id, status="evaluating")
        store.begin_stage(task_id, "evaluation")
        try:
            evaluation = evaluate_package(
                task_id,
                context=context,
                ingest=ingest_state,
                labels=_labels_from_payload(ingest_state),
                package_root=package,
                replay=replay,
                auto_adopt=auto_adopt,
                candidate_version=str((aggregate.get("ability") or {}).get("new_version") or "")
                or None,
            )
            store.record_stage(task_id, "evaluation", evaluation)
            decision = str(evaluation.get("decision") or "manual_review")
            logger.info(
                "[evolution:%s] 阶段 5/5 评测完成 决策=%s",
                task_id,
                _display(decision, _DECISION_ZH),
            )
            adoption: dict[str, Any] | None = None
            if decision == "adopt":
                if install_root is None:
                    raise TaskStateError("评测为 adopt，但未提供 install_root")
                adoption = install_package(package, install_root=install_root)
                adoption["task_id"] = task_id
                evaluation["adoption"] = adoption
                store.record_stage(task_id, "evaluation", evaluation)
                store.update_task(
                    task_id,
                    status="done",
                    result_version=str(adoption.get("version") or ""),
                    finished_at=finish_time(),
                )
                final_status = "done"
            else:
                final_status = "rejected" if decision == "reject" else "done"
                store.update_task(task_id, status=final_status, finished_at=finish_time())
            report = build_report_from_states(
                task_id,
                context=context,
                ingest=ingest_state,
                analysis=analysis,
                synthesis=synthesis,
                aggregate=aggregate,
                evaluation=evaluation,
                adoption=adoption,
                mode=mode,
                status=final_status,
                decision=decision,
            )
        finally:
            shutil.rmtree(package.parent, ignore_errors=True)
        return {
            "task_id": task_id,
            "status": final_status,
            "ingest": ingest,
            "analysis": analysis,
            "synthesis": synthesis,
            "aggregate": aggregate,
            "evaluation": evaluation,
            "adopted": adoption,
            "decision": decision,
            "report": report,
        }
