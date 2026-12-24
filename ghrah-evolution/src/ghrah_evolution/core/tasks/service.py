# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""任务装配与采集流水线。

本模块只编排已实现的阶段，不复制阶段内部逻辑：
- ``create_task`` 冻结来源清单、基线、报告与标签快照；
- ``run_task`` 依次执行轨迹重建、目标识别、label 判定、参与分析与留出集，
  并生成 pending 子任务。
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ghrah_evolution.core.domain.errors import TaskNotFoundError, TaskStateError
from ghrah_evolution.core.domain.ids import trajectory_id
from ghrah_evolution.core.domain.models import (
    AbilityBase,
    MemberBase,
    SessionTrajectory,
    SubtaskRecord,
    TaskRecord,
)
from ghrah_evolution.core.domain.ports import GoalJudge, LabelJudge
from ghrah_evolution.core.ingest.goals import identify_goals
from ghrah_evolution.core.ingest.labeling import derive_labels
from ghrah_evolution.core.ingest.labels import label_snapshot
from ghrah_evolution.core.ingest.participation import (
    build_eval_split,
    build_participation,
)
from ghrah_evolution.core.source.sqlite import SqliteSessionSource
from ghrah_evolution.core.source.trajectory import normalize_session
from ghrah_evolution.core.tasks.sources import grouped_pool_refs
from ghrah_evolution.core.tasks.store import TaskStore

__all__ = ["create_task", "run_task"]


def _digest(value: Any) -> str:
    text = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode()).hexdigest()


def _source_sha256(path: Path) -> str:
    if not path.is_file():
        raise TaskStateError(f"来源会话库不存在: {path}")
    return "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()


def _check_report(report: dict[str, Any]) -> dict[str, Any]:
    admissible = report.get("admissible_for_evolution", report.get("admissible"))
    if admissible is not True:
        raise TaskStateError("准入报告不允许演化")
    return report


def _pool_refs(
    source: Path,
    session_ids: tuple[str, ...] | None = None,
    *,
    project_id: str | None = None,
) -> list[dict[str, Any]]:
    selected = set(session_ids) if session_ids is not None else None
    refs: list[dict[str, Any]] = []
    with SqliteSessionSource.open(source) as session_source:
        for session in session_source.list_sessions():
            if selected is not None and session.session_id not in selected:
                continue
            branch = session_source.choose_branch(session)
            nodes = session_source.nodes(session.session_id, branch.branch_id)
            if not nodes:
                continue
            started_at = str(nodes[0]["timestamp"] or session.created_at or "")
            ref: dict[str, Any] = {
                "traj_id": trajectory_id(session.session_id, branch.branch_id, started_at),
                "session_id": session.session_id,
                "branch_id": branch.branch_id,
                "start_node_id": str(nodes[0]["id"]),
                "end_node_id": str(nodes[-1]["id"]),
            }
            if project_id is not None:
                ref["project_id"] = project_id
                ref["source_db"] = str(source)
            refs.append(ref)
    return refs


def create_task(
    *,
    task_id: str,
    ability: AbilityBase,
    source: str | Path | None = None,
    check_report: dict[str, Any],
    out_root: str | Path,
    created_at: str,
    label_root: str | Path | None = None,
    session_ids: tuple[str, ...] | None = None,
    selections: list[dict[str, Any]] | None = None,
) -> TaskRecord:
    """创建任务并把公共输入写入 ``task_context``；不创建任务目录。"""
    with TaskStore(Path(out_root) / "evolution.db") as store:
        try:
            store.get_task(task_id)
        except TaskNotFoundError:
            pass
        else:
            raise TaskStateError(f"任务已存在: {task_id}")
        report = _check_report(check_report)
        selection_items = [dict(item) for item in (selections or [])]
        if selection_items:
            grouped: dict[Path, dict[str, Any]] = {}
            for item in selection_items:
                source_value = item.get("source_db")
                if not source_value:
                    raise TaskStateError("跨 project 选择缺少 source_db")
                item_source = Path(str(source_value)).expanduser().resolve()
                project_id = str(item.get("project_id") or "")
                slot = grouped.setdefault(
                    item_source,
                    {"sessions": [], "project_ids": set()},
                )
                slot["sessions"].append(str(item["session_id"]))
                if project_id:
                    slot["project_ids"].add(project_id)
            refs: list[dict[str, Any]] = []
            source_snapshots: list[dict[str, Any]] = []
            for item_source in sorted(grouped, key=lambda path: str(path)):
                slot = grouped[item_source]
                project_ids = sorted(slot["project_ids"])
                if len(project_ids) > 1:
                    raise TaskStateError("一个来源库只能对应一个 project")
                project_id = project_ids[0] if project_ids else None
                refs.extend(
                    _pool_refs(
                        item_source,
                        tuple(slot["sessions"]),
                        project_id=project_id,
                    )
                )
                source_snapshots.append(
                    {
                        "kind": "sqlite",
                        "project_id": project_id,
                        "path": str(item_source),
                        "sha256": _source_sha256(item_source),
                    }
                )
        else:
            if source is None:
                raise TaskStateError("缺少来源库或轨迹选择")
            source_path = Path(source).expanduser().resolve()
            refs = _pool_refs(source_path, session_ids)
            source_snapshots = [
                {
                    "kind": "sqlite",
                    "path": str(source_path),
                    "sha256": _source_sha256(source_path),
                }
            ]
        if not refs:
            raise TaskStateError("来源会话没有可用的节点")
        pool = {
            "count": len(refs),
            "sha256": _digest(refs),
            "refs": refs,
        }
        source_snapshot = source_snapshots[0]
        traj_ids = [str(ref["traj_id"]) for ref in refs]
        snapshot = label_snapshot(
            label_root or Path(out_root) / "label_events",
            as_of=created_at,
            traj_ids=traj_ids,
        )
        context = {
            "task_id": task_id,
            "ability": {
                "full_name": ability.full_name,
                "version": ability.version,
                "digest": ability.digest,
                "package_root": str(ability.package_root),
            },
            "check_report": report,
            "pool": pool,
            "source": source_snapshot,
            "sources": source_snapshots,
            "selections": selection_items,
            "label_snapshot": {
                "as_of": snapshot["as_of"],
                "sha256": snapshot["sha256"],
                "count": snapshot["count"],
            },
            "members": [
                {"key": member.key, "type": member.type, "member_sha256": member.sha256}
                for member in ability.members
            ],
            "created_at": created_at,
        }
        record = TaskRecord(
            task_id=task_id,
            status="created",
            created_at=created_at,
        )
        store.create_task(record, context)
        return record


def _load_trajectories(context: dict[str, Any]) -> list[SessionTrajectory]:
    """从 context 的来源库重建轨迹，不写轨迹包。"""
    trajectories: list[SessionTrajectory] = []
    for source_snapshot, refs in grouped_pool_refs(context):
        with SqliteSessionSource.open(Path(str(source_snapshot["path"]))) as session_source:
            for ref in refs:
                trajectories.append(
                    normalize_session(
                        session_source,
                        str(ref["session_id"]),
                        branch_id=str(ref["branch_id"]) or None,
                    )
                )
    return trajectories


def _create_subtasks(
    store: TaskStore,
    task_id: str,
    context: dict[str, Any],
    participation: dict[str, Any],
    *,
    timestamp: str,
) -> None:
    """只为“可演化且至少参与一条轨迹”的成员建子任务。"""
    base_by_key = {str(item["key"]): item for item in context.get("members", [])}
    for item in participation["members"]:
        if not item["evolvable"] or int(item.get("participating_trajectories", 0)) <= 0:
            continue
        base = base_by_key.get(str(item["key"]))
        if base is None:
            continue
        store.create_subtask(
            SubtaskRecord(
                task_id=task_id,
                member_key=str(item["key"]),
                member_type=str(base["type"]),
                member_sha256=str(base["member_sha256"]),
                status="pending",
                attempts=0,
                updated_at=timestamp,
            )
        )


def run_task(
    task_id: str,
    *,
    out_root: str | Path,
    judge: GoalJudge,
    label_judge: LabelJudge | None = None,
    trajectories: Sequence[SessionTrajectory] | None = None,
    now: str | None = None,
) -> dict[str, Any]:
    """执行 ingest：轨迹重建 → P0 → label → 参与分析 → 留出集。

    所有中间结果都在内存中返回；``task_context`` 与 ``task_state`` 是唯一持久化。
    """
    timestamp = now or datetime.now(UTC).isoformat()
    with TaskStore(Path(out_root) / "evolution.db") as store:
        task = store.get_task(task_id)
        if task.status not in {"created", "ingesting"}:
            raise TaskStateError(f"任务状态不允许运行: {task.status}")
        store.update_task(task_id, status="ingesting", started_at=timestamp)
        context = store.get_context(task_id).context
        if trajectories is None:
            selected = _load_trajectories(context)
        else:
            selected = list(trajectories)
            if not selected:
                raise TaskStateError("没有可执行的轨迹")
        goal_report = identify_goals(selected, judge)
        if goal_report.status == "no_included":
            store.update_task(
                task_id,
                status="rejected",
                error_code="E-CFG-002",
                finished_at=now or datetime.now(UTC).isoformat(),
            )
            return {"task_id": task_id, "status": "rejected", "goal_report": goal_report}
        if goal_report.status == "manual_review":
            store.update_task(
                task_id,
                status="rejected",
                error_code="E-FILTER-001",
                finished_at=now or datetime.now(UTC).isoformat(),
            )
            return {"task_id": task_id, "status": "rejected", "goal_report": goal_report}
        labels = derive_labels(goal_report, judge=label_judge)
        ability = context["ability"]
        base_members = tuple(
            MemberBase(
                key=item["key"],
                type=item["type"],
                sha256=item["member_sha256"],
            )
            for item in context["members"]
        )
        if label_judge is None:
            included = [record.trajectory for record in goal_report.included]
            eval_records = goal_report.records
        else:
            resolved_ids = {record.trajectory.traj_id for record in labels}
            included = [record.trajectory for record in labels]
            eval_records = tuple(
                record
                for record in goal_report.records
                if record.filter_status != "included" or record.trajectory.traj_id in resolved_ids
            )
        participation = build_participation(
            included,
            task_id=task_id,
            ability_full_name=str(ability["full_name"]),
            base_members=base_members,
        )
        eval_split = build_eval_split(eval_records, task_id=task_id)
        if not participation["summary"]["evolvable"]:
            store.update_task(
                task_id,
                status="rejected",
                error_code="no_evolvable_member",
                finished_at=now or datetime.now(UTC).isoformat(),
            )
            return {
                "task_id": task_id,
                "status": "rejected",
                "goal_report": goal_report,
                "participation": participation,
            }
        _create_subtasks(store, task_id, context, participation, timestamp=timestamp)
        store.update_task(task_id, status="running")
        return {
            "task_id": task_id,
            "status": "running",
            "goal_report": goal_report,
            "label_records": labels,
            "labels": {record.trajectory.traj_id: record.label for record in labels},
            "trajectories": selected,
            "participation": participation,
            "eval_split": eval_split,
        }
