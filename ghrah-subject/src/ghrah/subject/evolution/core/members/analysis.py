# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""成员分析：单轨迹诊断与经验蒸馏。

成员是否参与由 ingest 的参与表决定；本模块只消费裁剪后的轨迹与 label，
把 P2/P3 输出压成 records，并把结果汇总为 ``analysis`` 阶段状态。
"""

from __future__ import annotations

import hashlib
import logging
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ghrah.subject.evolution.core.domain.errors import TaskNotFoundError
from ghrah.subject.evolution.core.domain.models import Label, MemberExtraction, SessionTrajectory
from ghrah.subject.evolution.core.domain.ports import MemberJudge
from ghrah.subject.evolution.core.members.gates import gate_records
from ghrah.subject.evolution.core.progress import progress
from ghrah.subject.evolution.core.tasks.store import TaskStore

logger = logging.getLogger(__name__)

__all__ = [
    "analyze_member",
    "cluster_records",
    "run_analysis_stage",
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
    """确定性 fallback 聚类；无标题的记录归入“未分类”，不丢记录。

    这不是 P8 的机制聚类：它只按提取标题的 casefold 精确分组。真实运行时优先
    使用 ``ClusterJudge``（P8）；模型不可用或输出为空时才回退到本函数。
    """
    groups: dict[str, list[dict[str, Any]]] = {}
    for record in records:
        title = _cluster_title(record) or "未分类"
        groups.setdefault(title.casefold(), []).append(record)
    clusters: list[dict[str, Any]] = []
    for key, items in groups.items():
        digest = hashlib.sha256(key.encode()).hexdigest()[:8]
        member_key = str(items[0].get("member_key", ""))
        title = _cluster_title(items[0]) or "未分类"
        clusters.append(
            {
                "cluster_id": f"cluster-{digest}",
                "member_key": member_key,
                "title": title,
                "mechanism": title,
                "count": len(items),
                "record_ids": [str(item["record_id"]) for item in items],
                "evidence_turns": [],
                "representative": "",
                "basis": "fallback",
            }
        )
    clusters.sort(key=lambda item: (-int(item["count"]), str(item["title"])))
    return clusters


def _serialize(value: Any) -> Any:
    if isinstance(value, tuple):
        return [_serialize(item) for item in value]
    if isinstance(value, dict):
        return {str(key): _serialize(item) for key, item in value.items()}
    return value


def _record(
    trajectory: SessionTrajectory,
    label: Label,
    member_key: str,
    extraction: MemberExtraction,
) -> dict[str, Any]:
    # label 只保留判定摘要，不把完整 evidence/transcript 再复制进成员 records。
    return {
        "record_id": f"{trajectory.traj_id}__{member_key}",
        "traj_id": trajectory.traj_id,
        "member_key": member_key,
        "role": extraction.role,
        "label": {
            "status": label.status,
            "basis": label.basis,
            "confidence": label.confidence,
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
    labels: dict[str, Label],
    *,
    task_id: str,
    member_key: str,
    member_type: str,
    member_sha256: str,
    ability_version: str,
    judge: MemberJudge,
    member_text: str = "",
    created_at: str,
) -> dict[str, Any]:
    """对成员参与的轨迹做单轨迹诊断与经验蒸馏。

    每条 record 同时包含证据层（带轮次的 failure_causes / lean_path）和蒸馏层
    （failure_memory / success_memory / novel_knowledge），跨轨迹共性由后续 P8 处理。
    """
    records: list[dict[str, Any]] = []
    stats = {
        "failure": 0,
        "success": 0,
        "unknown": 0,
        "skipped_no_signal": 0,
        "rejected": 0,
    }
    for trajectory in progress(
        trajectories,
        desc=f"P2/P3 成员 {member_key}",
        total=len(trajectories),
        unit="条轨迹",
    ):
        label = labels.get(trajectory.traj_id)
        if label is None or label.status == "unknown":
            stats["unknown"] += 1
            continue
        if label.status == "fail":
            extraction = judge.analyze_failure(
                trajectory, member_key, label, member_text=member_text
            )
            stats["failure"] += 1
        elif label.status == "pass":
            extraction = judge.analyze_success(
                trajectory, member_key, label, member_text=member_text
            )
            stats["success"] += 1
        else:
            stats["unknown"] += 1
            continue
        records.append(_record(trajectory, label, member_key, extraction))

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
            "label_basis_mix": {
                "verifier": 0,
                "attestation": 0,
                "rule": 0,
                "rubric": 0,
            },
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


def run_analysis_stage(
    task_id: str,
    *,
    context: dict[str, Any],
    trajectories: Sequence[SessionTrajectory],
    labels: dict[str, Label],
    participation: dict[str, Any],
    judge: MemberJudge,
    store: TaskStore,
    now: str | None = None,
) -> dict[str, Any]:
    """执行 ``analysis`` 阶段并返回阶段 payload。

    轨迹与 label 由 ``ingest`` 在内存中传入；本函数不写任务目录、不写
    ``records.json``，只把精简后的 records 汇总为一份阶段状态。
    """
    timestamp = now or datetime.now(UTC).isoformat()
    ability = context["ability"]
    base_members = {str(item["key"]): item for item in context.get("members", [])}
    by_id = {trajectory.traj_id: trajectory for trajectory in trajectories}
    members: list[dict[str, Any]] = []
    totals = {"records": 0, "rejected": 0}
    for item in participation.get("members", []):
        key = str(item.get("key"))
        if not item.get("evolvable") or int(item.get("participating_trajectories", 0)) <= 0:
            continue
        base = base_members.get(key)
        if base is None:
            continue
        try:
            store.update_subtask(task_id, key, status="running", attempts=1)
        except TaskNotFoundError:
            continue
        wanted = [str(value) for value in item.get("participating_traj_ids", [])]
        selected = [by_id[value] for value in wanted if value in by_id]
        skill = Path(str(ability["package_root"])) / "skills" / key / "SKILL.md"
        member_text = skill.read_text(encoding="utf-8")[:12000] if skill.is_file() else ""
        try:
            result = analyze_member(
                selected,
                labels,
                task_id=task_id,
                member_key=key,
                member_type=str(base.get("type") or "unknown"),
                member_sha256=str(base.get("member_sha256") or ""),
                ability_version=str(ability["version"]),
                judge=judge,
                member_text=member_text,
                created_at=timestamp,
            )
        except Exception as exc:
            logger.exception("[evolution:%s] 成员 %s 分析失败", task_id, key)
            try:
                store.update_subtask(task_id, key, status="failed", last_error=str(exc))
            except TaskNotFoundError:
                pass
            members.append(
                {
                    "member_key": key,
                    "status": "failed",
                    "error": str(exc)[:500],
                    "records": [],
                    "rejected": [],
                }
            )
            continue
        records = list(result.get("records", []))
        rejected = list(result.get("rejected", []))
        totals["records"] += len(records)
        totals["rejected"] += len(rejected)
        try:
            store.update_subtask(task_id, key, status="succeeded")
        except TaskNotFoundError:
            pass
        members.append(
            {
                "member_key": key,
                "status": "succeeded",
                "error": None,
                "records": records,
                "rejected": [
                    {
                        "record_id": str(entry.get("record", {}).get("record_id") or ""),
                        "reasons": list(entry.get("reasons", [])),
                    }
                    for entry in rejected
                ],
            }
        )
    return {
        "schema_version": 2,
        "members": members,
        "summary": totals,
    }
