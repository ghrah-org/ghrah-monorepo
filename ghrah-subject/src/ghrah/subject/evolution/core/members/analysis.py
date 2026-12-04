# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""成员分析子任务。

只做证据收集与记录集产出：读取 included 轨迹及其会话 outcome，按成员是否参与
筛选，调用 ``MemberJudge`` 的 P2/P3 端口。没有模型时用 ``StaticMemberJudge``
返回空提取，不造假教训。
"""

from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ghrah.subject.evolution.core.domain.errors import TaskStateError
from ghrah.subject.evolution.core.domain.layout import TaskLayout
from ghrah.subject.evolution.core.domain.models import MemberExtraction, Outcome, SessionTrajectory
from ghrah.subject.evolution.core.domain.ports import MemberJudge
from ghrah.subject.evolution.core.members.gates import gate_records
from ghrah.subject.evolution.core.source.sqlite import SqliteSessionSource
from ghrah.subject.evolution.core.source.trajectory import normalize_session
from ghrah.subject.evolution.core.tasks.sources import grouped_pool_refs
from ghrah.subject.evolution.core.tasks.store import TaskStore

logger = logging.getLogger(__name__)

__all__ = [
    "analyze_member",
    "cluster_records",
    "run_member_subtask",
    "run_pending_subtasks",
]


def _cluster_title(record: dict[str, Any]) -> str | None:
    for key in ("failure_causes", "success_memory"):
        items = record.get(key)
        if isinstance(items, list) and items and isinstance(items[0], dict):
            title = items[0].get("title")
            if isinstance(title, str) and title.strip():
                return title.strip()
    return None


def cluster_records(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """按提取标题做确定性归并；无标题的记录不强行聚类。"""
    groups: dict[str, list[dict[str, Any]]] = {}
    for record in records:
        title = _cluster_title(record)
        if title is None:
            continue
        groups.setdefault(title.casefold(), []).append(record)
    clusters: list[dict[str, Any]] = []
    for key, items in groups.items():
        digest = hashlib.sha256(key.encode()).hexdigest()[:8]
        member_key = str(items[0].get("member_key", ""))
        clusters.append(
            {
                "cluster_id": f"cluster-{digest}",
                "member_key": member_key,
                "title": _cluster_title(items[0]),
                "count": len(items),
                "record_ids": [str(item["record_id"]) for item in items],
                "basis": "model",
            }
        )
    clusters.sort(key=lambda item: (-int(item["count"]), str(item["title"])))
    return clusters


def _participates(
    trajectory: SessionTrajectory,
    ability_full_name: str,
    member_key: str,
) -> bool:
    for ability in trajectory.abilities:
        if ability.full_name != ability_full_name:
            continue
        for member in ability.members:
            if member.key == member_key and (member.called or member.loaded_turns):
                return True
    return False


def _serialize(value: Any) -> Any:
    if isinstance(value, tuple):
        return [_serialize(item) for item in value]
    if isinstance(value, dict):
        return {str(key): _serialize(item) for key, item in value.items()}
    return value


def _record(
    trajectory: SessionTrajectory,
    outcome: Outcome,
    member_key: str,
    extraction: MemberExtraction,
) -> dict[str, Any]:
    return {
        "record_id": f"{trajectory.traj_id}__{member_key}",
        "traj_id": trajectory.traj_id,
        "member_key": member_key,
        "role": extraction.role,
        "outcome": {
            "status": outcome.status,
            "basis": outcome.basis,
            "confidence": outcome.confidence,
        },
        "failure_causes": _serialize(extraction.failure_causes),
        "failure_memory": _serialize(extraction.failure_memory),
        "lean_path": _serialize(extraction.lean_path),
        "success_memory": _serialize(extraction.success_memory),
        "novel_knowledge": _serialize(extraction.novel_knowledge),
        "out_of_scope": list(extraction.out_of_scope),
        "scope_note": extraction.scope_note,
    }


def analyze_member(
    trajectories: tuple[SessionTrajectory, ...] | list[SessionTrajectory],
    outcomes: dict[str, Outcome],
    *,
    task_id: str,
    ability_full_name: str,
    member_key: str,
    member_type: str,
    member_sha256: str,
    ability_version: str,
    judge: MemberJudge,
    member_text: str = "",
    created_at: str,
) -> dict[str, Any]:
    """对一批轨迹做成员级分析，返回可直接写出的 records 结构。"""
    records: list[dict[str, Any]] = []
    stats = {
        "failure": 0,
        "success": 0,
        "unknown": 0,
        "skipped_not_involved": 0,
        "skipped_no_signal": 0,
        "rejected": 0,
    }
    for trajectory in trajectories:
        outcome = outcomes.get(trajectory.traj_id)
        if not _participates(trajectory, ability_full_name, member_key):
            stats["skipped_not_involved"] += 1
            continue
        if outcome is None or outcome.status == "unknown":
            stats["unknown"] += 1
            continue
        if outcome.status == "fail":
            extraction = judge.analyze_failure(
                trajectory, member_key, outcome, member_text=member_text
            )
            stats["failure"] += 1
        elif outcome.status == "pass":
            extraction = judge.analyze_success(
                trajectory, member_key, outcome, member_text=member_text
            )
            stats["success"] += 1
        else:
            stats["unknown"] += 1
            continue
        records.append(_record(trajectory, outcome, member_key, extraction))

    turn_count = max(
        (line.turn for trajectory in trajectories for line in trajectory.transcript),
        default=1,
    )
    records, rejected = gate_records(
        records,
        member_key=member_key,
        turn_count=turn_count,
        base_text=member_text,
    )
    stats["rejected"] = len(rejected)
    label_mode = "labeled"
    if stats["failure"] and not stats["success"]:
        label_mode = "negative_only"
    elif stats["success"] and not stats["failure"]:
        label_mode = "success_only"
    elif not stats["failure"] and not stats["success"]:
        label_mode = "no_extraction"
    return {
        "run": {
            "task_id": task_id,
            "member_key": member_key,
            "member_type": member_type,
            "member_sha256": member_sha256,
            "ability_version": ability_version,
            "sampling_tier": "all",
            "label_mode": label_mode,
            "label_yield": round(
                (stats["failure"] + stats["success"]) / max(len(trajectories), 1), 4
            ),
            "label_basis_mix": {"verifier": 0, "attestation": 0, "rule": 0, "rubric": 0},
            "data_health": "ok",
            "prompt_versions": {"P2": "unknown", "P3": "unknown"},
            "created_at": created_at,
            "stats": stats,
        },
        "records": records,
        "rejected": rejected,
        "clusters": cluster_records(records),
        "member_text_chars": len(member_text),
    }


def _write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(value, ensure_ascii=False, indent=2, sort_keys=False) + "\n",
        encoding="utf-8",
    )


def _load_outcomes(layout: TaskLayout) -> dict[str, Outcome]:
    outcomes: dict[str, Outcome] = {}
    for path in sorted(layout.outcomes.glob("*.json")):
        payload = json.loads(path.read_text(encoding="utf-8"))
        outcome = payload.get("outcome")
        if not isinstance(outcome, dict):
            continue
        outcomes[str(payload.get("traj_id", path.stem))] = Outcome(
            status=str(outcome.get("status", "unknown")),
            basis=str(outcome.get("basis", "none")),
            confidence=str(outcome.get("confidence", "low")),
            failure_mode=outcome.get("failure_mode"),
            state=str(outcome.get("state", "provisional")),
            conflict=bool(outcome.get("conflict", False)),
            evidence=tuple(outcome.get("evidence", ())),
        )
    return outcomes


def _trajectories(layout: TaskLayout, snapshot: dict[str, Any]) -> list[SessionTrajectory]:
    result: list[SessionTrajectory] = []
    for source_snapshot, refs in grouped_pool_refs(snapshot):
        with SqliteSessionSource.open(Path(str(source_snapshot["path"]))) as session_source:
            for ref in refs:
                result.append(
                    normalize_session(
                        session_source,
                        str(ref["session_id"]),
                        branch_id=str(ref["branch_id"]) or None,
                    )
                )
    return result


def run_member_subtask(
    task_id: str,
    *,
    root: str | Path,
    member_key: str,
    judge: MemberJudge,
    now: str | None = None,
) -> dict[str, Any]:
    """执行一个成员子任务并写 records/clusters/outcome。"""
    timestamp = now or datetime.now(UTC).isoformat()
    layout = TaskLayout(Path(root) / task_id)
    snapshot = json.loads(layout.task_json.read_text(encoding="utf-8"))
    ability = snapshot["ability"]
    with TaskStore(layout.task_db) as store:
        subtask = store.get_subtask(task_id, member_key)
        if subtask.status not in {"pending", "failed"}:
            raise TaskStateError(f"子任务状态不允许运行: {subtask.status}")
        store.update_subtask(task_id, member_key, status="running", attempts=1)
    try:
        trajectories = _trajectories(layout, snapshot)
        outcomes = _load_outcomes(layout)
        logger.info(
            "[evolution:%s] member %s analysis start trajectories=%s outcomes=%s",
            task_id,
            member_key,
            len(trajectories),
            len(outcomes),
        )
        skill_path = Path(str(ability["package_root"])) / "skills" / member_key / "SKILL.md"
        member_text = skill_path.read_text(encoding="utf-8") if skill_path.is_file() else ""
        result = analyze_member(
            trajectories,
            outcomes,
            task_id=task_id,
            ability_full_name=str(ability["full_name"]),
            member_key=member_key,
            member_type=subtask.member_type,
            member_sha256=subtask.member_sha256,
            ability_version=str(ability["version"]),
            judge=judge,
            member_text=member_text,
            created_at=timestamp,
        )
        member_dir = layout.member_dir(member_key)
        _write_json(member_dir / "records.json", result)
        logger.info(
            "[evolution:%s] member %s analysis done records=%s",
            task_id,
            member_key,
            len(result.get("records", [])),
        )
        _write_json(
            member_dir / "outcome.json",
            {
                "member_key": member_key,
                "status": "succeeded",
                "verified": False,
                "patch_changes": 0,
                "rejected": [],
            },
        )
        with TaskStore(layout.task_db) as store:
            store.update_subtask(task_id, member_key, status="succeeded")
        return result
    except Exception as exc:
        logger.exception("[evolution:%s] member %s analysis failed: %s", task_id, member_key, exc)
        with TaskStore(layout.task_db) as store:
            store.update_subtask(
                task_id,
                member_key,
                status="failed",
                last_error=str(exc)[:500],
            )
        raise


def run_pending_subtasks(
    task_id: str,
    *,
    root: str | Path,
    judge: MemberJudge,
    now: str | None = None,
    should_cancel: Callable[[], bool] | None = None,
) -> list[dict[str, Any]]:
    """并发前的最小串行执行；单个失败不阻塞其它子任务。"""
    layout = TaskLayout(Path(root) / task_id)
    with TaskStore(layout.task_db) as store:
        subtasks = store.list_subtasks(task_id)
    logger.info(
        "[evolution:%s] member subtasks pending=%s total=%s",
        task_id,
        sum(1 for item in subtasks if item.status == "pending"),
        len(subtasks),
    )
    results: list[dict[str, Any]] = []
    for subtask in subtasks:
        if should_cancel is not None and should_cancel():
            break
        if subtask.status != "pending":
            continue
        try:
            results.append(
                run_member_subtask(
                    task_id,
                    root=root,
                    member_key=subtask.member_key,
                    judge=judge,
                    now=now,
                )
            )
        except Exception:
            continue
    return results
