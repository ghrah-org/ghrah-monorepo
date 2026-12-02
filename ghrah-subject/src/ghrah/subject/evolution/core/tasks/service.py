# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""任务装配与采集流水线。

本模块只编排已实现的阶段，不复制阶段内部逻辑：
- ``create_task`` 冻结来源清单、基线、报告与标签快照；
- ``run_task`` 依次执行轨迹重建、目标识别、会话 outcome、参与分析与留出集，
  并生成 pending 子任务。
"""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ghrah.subject.evolution.core.domain.errors import TaskStateError
from ghrah.subject.evolution.core.domain.ids import trajectory_id
from ghrah.subject.evolution.core.domain.layout import TaskLayout
from ghrah.subject.evolution.core.domain.models import (
    AbilityBase,
    MemberBase,
    SessionTrajectory,
    SubtaskRecord,
    TaskRecord,
)
from ghrah.subject.evolution.core.domain.ports import GoalJudge
from ghrah.subject.evolution.core.ingest.goals import identify_goals
from ghrah.subject.evolution.core.ingest.labels import label_snapshot, write_label_snapshot
from ghrah.subject.evolution.core.ingest.outcomes import derive_outcomes
from ghrah.subject.evolution.core.ingest.participation import (
    build_eval_split,
    build_participation,
    write_eval_split,
    write_participation,
)
from ghrah.subject.evolution.core.source.sqlite import SqliteSessionSource
from ghrah.subject.evolution.core.source.trajectory import (
    normalize_session,
    write_trajectory_package,
)
from ghrah.subject.evolution.core.tasks.store import TaskStore

__all__ = ["create_task", "run_task"]


def _digest(value: Any) -> str:
    text = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode()).hexdigest()


def _write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temp_name = tempfile.mkstemp(prefix=".json.", suffix=".tmp", dir=path.parent)
    os.close(handle)
    temp = Path(temp_name)
    try:
        temp.write_text(
            json.dumps(value, ensure_ascii=False, indent=2, sort_keys=False) + "\n",
            encoding="utf-8",
        )
        os.replace(temp, path)
    except OSError:
        temp.unlink(missing_ok=True)
        raise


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
            refs.append(
                {
                    "traj_id": trajectory_id(session.session_id, branch.branch_id, started_at),
                    "session_id": session.session_id,
                    "branch_id": branch.branch_id,
                    "start_node_id": str(nodes[0]["id"]),
                    "end_node_id": str(nodes[-1]["id"]),
                }
            )
    return refs


def create_task(
    *,
    task_id: str,
    ability: AbilityBase,
    source: str | Path,
    check_report: dict[str, Any],
    out_root: str | Path,
    created_at: str,
    label_root: str | Path | None = None,
    session_ids: tuple[str, ...] | None = None,
) -> TaskRecord:
    """创建任务并冻结输入快照；只登记，不执行轨迹重建。"""
    layout = TaskLayout(Path(out_root) / task_id)
    if layout.task_json.exists():
        raise TaskStateError(f"任务已存在: {task_id}")
    layout.ensure()
    source_path = Path(source).expanduser().resolve()
    report = _check_report(check_report)
    refs = _pool_refs(source_path, session_ids)
    if not refs:
        raise TaskStateError("来源会话没有可用的节点")
    pool = {
        "count": len(refs),
        "sha256": _digest(refs),
        "refs": refs,
    }
    source_snapshot = {
        "kind": "sqlite",
        "path": str(source_path),
        "sha256": _source_sha256(source_path),
    }
    traj_ids = [str(ref["traj_id"]) for ref in refs]
    snapshot = label_snapshot(
        label_root or layout.root / "label_events",
        as_of=created_at,
        traj_ids=traj_ids,
    )
    write_label_snapshot(layout.label_snapshot_json, snapshot)
    task_snapshot = {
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
    _write_json(layout.task_json, task_snapshot)
    record = TaskRecord(
        task_id=task_id,
        ability_full_name=ability.full_name,
        base_version=ability.version,
        base_digest=ability.digest,
        pool_sha256=pool["sha256"],
        report_sha256=report.get("sha256") or _digest(report),
        status="created",
        created_at=created_at,
    )
    with TaskStore(layout.task_db) as store:
        store.create_task(record)
    return record


def _trajectories_for_pool(
    source: Path,
    refs: list[dict[str, Any]],
    layout: TaskLayout,
) -> list[SessionTrajectory]:
    trajectories: list[SessionTrajectory] = []
    with SqliteSessionSource.open(source) as session_source:
        for ref in refs:
            trajectory = normalize_session(
                session_source,
                str(ref["session_id"]),
                branch_id=str(ref["branch_id"]) or None,
            )
            target = layout.trajectories / trajectory.traj_id
            if not target.exists():
                write_trajectory_package(trajectory, layout.trajectories)
            trajectories.append(trajectory)
    return trajectories


def _subtasks(
    layout: TaskLayout,
    task_id: str,
    participation: dict[str, Any],
    ability: AbilityBase,
) -> None:
    base_by_key = {member.key: member for member in ability.members}
    with TaskStore(layout.task_db) as store:
        for item in participation["members"]:
            if not item["evolvable"]:
                continue
            base = base_by_key.get(item["key"])
            if base is None:
                continue
            member_dir = layout.member_dir(item["key"])
            member_dir.mkdir(parents=True, exist_ok=True)
            store.create_subtask(
                SubtaskRecord(
                    task_id=task_id,
                    member_key=item["key"],
                    member_type=item["type"],
                    member_sha256=item["member_sha256"],
                    status="pending",
                    run_dir=str(member_dir),
                    attempts=0,
                )
            )


def run_task(
    task_id: str,
    *,
    out_root: str | Path,
    judge: GoalJudge,
    now: str | None = None,
) -> dict[str, Any]:
    """执行轨迹重建 → 目标识别 → 会话 outcome → 参与分析，并生成 pending 子任务。

    不执行成员子任务、补丁合成或版本创建；它们由后续阶段接管。
    """
    timestamp = now or datetime.now(UTC).isoformat()
    layout = TaskLayout(Path(out_root) / task_id)
    if not layout.task_json.is_file():
        raise TaskStateError(f"任务快照不存在: {layout.task_json}")
    task_snapshot = json.loads(layout.task_json.read_text(encoding="utf-8"))
    with TaskStore(layout.task_db) as store:
        task = store.get_task(task_id)
        if task.status not in {"created", "ingesting", "analyzing"}:
            raise TaskStateError(f"任务状态不允许运行: {task.status}")
        store.update_task(task_id, status="ingesting", started_at=timestamp)
    source = Path(str(task_snapshot["source"]["path"]))
    refs = list(task_snapshot["pool"]["refs"])
    trajectories = _trajectories_for_pool(source, refs, layout)
    goal_report = identify_goals(
        trajectories,
        judge,
        trajectory_root=layout.trajectories,
        audit_root=layout.ingest,
    )
    if goal_report.status == "no_included":
        with TaskStore(layout.task_db) as store:
            store.update_task(task_id, status="rejected", error_code="E-CFG-002")
        return {"task_id": task_id, "status": "rejected", "goal_report": goal_report}
    if goal_report.status == "manual_review":
        with TaskStore(layout.task_db) as store:
            store.update_task(task_id, status="rejected", error_code="E-FILTER-001")
        return {"task_id": task_id, "status": "rejected", "goal_report": goal_report}

    outcomes = derive_outcomes(goal_report, outcome_root=layout.outcomes)
    ability = task_snapshot["ability"]
    base_members = tuple(
        MemberBase(
            key=item["key"],
            type=item["type"],
            sha256=item["member_sha256"],
        )
        for item in task_snapshot["members"]
    )
    included = [record.trajectory for record in goal_report.included]
    participation = build_participation(
        included,
        task_id=task_id,
        ability_full_name=str(ability["full_name"]),
        base_members=base_members,
    )
    write_participation(layout.participation_json, participation)
    eval_split = build_eval_split(goal_report.records, task_id=task_id)
    write_eval_split(layout.eval_split_json, eval_split)
    if not participation["summary"]["evolvable"]:
        with TaskStore(layout.task_db) as store:
            store.update_task(task_id, status="rejected", error_code="no_evolvable_member")
        return {
            "task_id": task_id,
            "status": "rejected",
            "goal_report": goal_report,
            "participation": participation,
        }

    _subtasks(
        layout,
        task_id,
        participation,
        AbilityBase(
            full_name=str(ability["full_name"]),
            version=str(ability["version"]),
            digest=str(ability["digest"]),
            package_root=Path(str(ability["package_root"])),
            members=base_members,
        ),
    )
    with TaskStore(layout.task_db) as store:
        store.update_task(task_id, status="running")
    return {
        "task_id": task_id,
        "status": "running",
        "goal_report": goal_report,
        "outcomes": outcomes,
        "participation": participation,
        "eval_split": eval_split,
    }
