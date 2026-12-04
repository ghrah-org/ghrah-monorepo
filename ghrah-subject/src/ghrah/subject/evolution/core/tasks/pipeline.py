# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""端到端编排：任务 → 成员分析 → 补丁 → 聚合 → 评测 → 可选采纳。

只调用已实现阶段函数，不复制阶段内部逻辑。无补丁时任务按 ``no_patch`` 结束；
有补丁但无重放端口时评测为 ``manual_review``，不会自动安装。
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from pathlib import Path
from typing import Any

from ghrah.subject.evolution.core.domain.errors import TaskStateError
from ghrah.subject.evolution.core.domain.layout import TaskLayout
from ghrah.subject.evolution.core.domain.ports import (
    GoalJudge,
    MemberJudge,
    PatchJudge,
    ReplayJudge,
)
from ghrah.subject.evolution.core.members.analysis import run_pending_subtasks
from ghrah.subject.evolution.core.patches.synthesis import run_member_synthesis
from ghrah.subject.evolution.core.release.adoption import adopt_task
from ghrah.subject.evolution.core.release.aggregate import aggregate_task
from ghrah.subject.evolution.core.release.evaluation import evaluate_task, evaluate_with_replay
from ghrah.subject.evolution.core.tasks.report import write_task_report
from ghrah.subject.evolution.core.tasks.service import run_task
from ghrah.subject.evolution.core.tasks.store import TaskStore

logger = logging.getLogger(__name__)

__all__ = ["run_task_end_to_end"]


def run_task_end_to_end(
    task_id: str,
    *,
    root: str | Path,
    goal_judge: GoalJudge,
    member_judge: MemberJudge,
    patch_judge: PatchJudge,
    now: str | None = None,
    replay: ReplayJudge | None = None,
    install_root: str | Path | None = None,
    should_cancel: Callable[[], bool] | None = None,
    auto_adopt: bool = False,
) -> dict[str, Any]:
    """跑完整知识轨；返回每阶段结果与最终 decision。"""
    if should_cancel is not None and should_cancel():
        raise TaskStateError("任务已取消")
    logger.info("[evolution:%s] stage 1/5 ingest start", task_id)
    ingest = run_task(task_id, out_root=root, judge=goal_judge, now=now)
    goal_report = ingest.get("goal_report")
    logger.info(
        "[evolution:%s] stage 1/5 ingest done status=%s pool=%s included=%s "
        "excluded=%s needs_review=%s",
        task_id,
        ingest.get("status"),
        goal_report.total if goal_report is not None else None,
        len(goal_report.included) if goal_report is not None else None,
        len(goal_report.excluded) if goal_report is not None else None,
        len(goal_report.needs_review) if goal_report is not None else None,
    )
    if ingest.get("status") == "rejected":
        report = write_task_report(
            task_id,
            root=root,
            mode="full",
            status="rejected",
            decision="rejected",
        )
        return {
            "task_id": task_id,
            "status": "rejected",
            "ingest": ingest,
            "report": report,
        }
    if should_cancel is not None and should_cancel():
        raise TaskStateError("任务已取消")
    logger.info("[evolution:%s] stage 2/5 member analysis start", task_id)
    members = run_pending_subtasks(
        task_id,
        root=root,
        judge=member_judge,
        now=now,
        should_cancel=should_cancel,
    )
    logger.info("[evolution:%s] stage 2/5 member analysis done members=%s", task_id, len(members))
    if should_cancel is not None and should_cancel():
        raise TaskStateError("任务已取消")
    synthesis: list[dict[str, Any]] = []
    with TaskStore(Path(root) / task_id / "evolution.db") as store:
        subtasks = store.list_subtasks(task_id)
    logger.info(
        "[evolution:%s] stage 3/5 patch synthesis start subtasks=%s", task_id, len(subtasks)
    )
    for subtask in subtasks:
        if subtask.status != "succeeded":
            continue
        synthesis.append(
            run_member_synthesis(
                task_id,
                root=root,
                member_key=subtask.member_key,
                judge=patch_judge,
            )
        )
    logger.info(
        "[evolution:%s] stage 3/5 patch synthesis done patches=%s",
        task_id,
        sum(int(item.get("patch_changes", 0)) for item in synthesis),
    )
    if should_cancel is not None and should_cancel():
        raise TaskStateError("任务已取消")
    layout = TaskLayout(Path(root) / task_id)
    with TaskStore(layout.task_db) as store:
        store.update_task(task_id, status="aggregating")
    logger.info("[evolution:%s] stage 4/5 aggregate start", task_id)
    aggregated = aggregate_task(task_id, root=root)
    logger.info(
        "[evolution:%s] stage 4/5 aggregate done status=%s",
        task_id,
        aggregated.get("status"),
    )
    if aggregated.get("status") == "no_patch":
        report = write_task_report(
            task_id,
            root=root,
            mode="full",
            status="rejected",
            decision="no_patch",
        )
        return {
            "task_id": task_id,
            "status": "no_patch",
            "ingest": ingest,
            "members": members,
            "synthesis": synthesis,
            "aggregate": aggregated,
            "report": report,
        }
    if should_cancel is not None and should_cancel():
        raise TaskStateError("任务已取消")
    logger.info("[evolution:%s] stage 5/5 evaluation start", task_id)
    if replay is not None:
        evaluation = evaluate_with_replay(task_id, root=root, replay=replay)
    else:
        evaluation = evaluate_task(task_id, root=root, auto_adopt=auto_adopt)
    logger.info(
        "[evolution:%s] stage 5/5 evaluation done decision=%s",
        task_id,
        evaluation.get("decision"),
    )
    decision = str(evaluation.get("decision", "manual_review"))
    adopted: dict[str, Any] | None = None
    if decision == "adopt":
        if install_root is None:
            raise TaskStateError("评测为 adopt，但未提供 install_root")
        adopted = adopt_task(task_id, root=root, install_root=install_root)
        final_status = "done"
    else:
        final_status = "rejected" if decision == "reject" else "done"
        with TaskStore(TaskLayout(Path(root) / task_id).task_db) as store:
            store.update_task(task_id, status=final_status)
    report = write_task_report(
        task_id,
        root=root,
        mode="full",
        status=final_status,
        decision=decision,
        adoption=adopted,
    )
    return {
        "task_id": task_id,
        "status": final_status,
        "ingest": ingest,
        "members": members,
        "synthesis": synthesis,
        "aggregate": aggregated,
        "evaluation": evaluation,
        "adopted": adopted,
        "decision": decision,
        "report": report,
    }
