# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""成员参与分析与留出集冻结。

参与证据只来自轨迹重建的归属表，不从成员正文推测。留出集按 ``session_id`` 整组
确定性切分；同一会话的全部轮次落在同一侧。
"""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
from pathlib import Path
from typing import Any

from ghrah.subject.evolution.core.domain.models import GoalRecord, MemberBase, SessionTrajectory

__all__ = [
    "build_eval_split",
    "build_participation",
    "write_eval_split",
    "write_participation",
]

_HOLDOUT_RATIO = 0.3


def _digest(value: Any) -> str:
    text = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode()).hexdigest()


def _write_json(path: str | Path, value: Any) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    handle, temp_name = tempfile.mkstemp(prefix=".json.", suffix=".tmp", dir=target.parent)
    os.close(handle)
    temp = Path(temp_name)
    try:
        temp.write_text(
            json.dumps(value, ensure_ascii=False, indent=2, sort_keys=False) + "\n",
            encoding="utf-8",
        )
        os.replace(temp, target)
    except OSError:
        temp.unlink(missing_ok=True)
        raise


def _member_usage(
    trajectory: SessionTrajectory,
    ability_full_name: str,
    member_key: str,
) -> tuple[int, int, int]:
    loaded = 0
    called = 0
    failed = 0
    for ability in trajectory.abilities:
        if ability.full_name != ability_full_name:
            continue
        for member in ability.members:
            if member.key != member_key:
                continue
            loaded += len(member.loaded_turns)
            called += member.called
            failed += member.failed
    return loaded, called, failed


def _status_for(member_type: str) -> tuple[bool, str, str | None]:
    if member_type == "skill":
        return True, "subtask", None
    if member_type == "operation":
        return False, "pending_code_track", "本期只留证据，代码轨上线后建子任务"
    if member_type == "mcp":
        return False, "external_mcp", "外部 MCP 只识别，不演化"
    return False, "kernel_immutable", "kernel 成员随源码发布"


def build_participation(
    trajectories: tuple[SessionTrajectory, ...] | list[SessionTrajectory],
    *,
    task_id: str,
    ability_full_name: str,
    base_members: tuple[MemberBase, ...] | list[MemberBase],
) -> dict[str, Any]:
    """生成参与表；每个成员给出证据计数、置信度和可演化状态。"""
    members: list[dict[str, Any]] = []
    participating = 0
    evolvable = 0
    skipped = 0
    for base in sorted(base_members, key=lambda item: item.key):
        total_loaded = 0
        total_called = 0
        total_failed = 0
        involved = 0
        for trajectory in trajectories:
            loaded, called, failed = _member_usage(trajectory, ability_full_name, base.key)
            total_loaded += loaded
            total_called += called
            total_failed += failed
            if loaded or called:
                involved += 1
        can_evolve, status, reason = _status_for(base.type)
        if involved:
            participating += 1
        if can_evolve:
            evolvable += 1
        else:
            skipped += 1
        members.append(
            {
                "key": base.key,
                "type": base.type,
                "member_sha256": base.sha256,
                "participating_trajectories": involved,
                "evidence": {
                    "loaded": total_loaded,
                    "called": total_called,
                    "failed": total_failed,
                    "run_script": 0,
                },
                "confidence": "high" if total_called else ("medium" if total_loaded else "low"),
                "evolvable": can_evolve,
                "status": status,
                "reason": reason,
                "subtask_id": f"{task_id}:{base.key}" if can_evolve else None,
            }
        )
    return {
        "members": members,
        "summary": {
            "participating": participating,
            "evolvable": evolvable,
            "skipped": skipped,
        },
    }


def write_participation(path: str | Path, report: dict[str, Any]) -> None:
    """原子写出 `participation.json`。"""
    _write_json(path, report)


def _holdout(session_id: str, task_id: str) -> bool:
    digest = hashlib.sha256(f"{task_id}|{session_id}".encode()).hexdigest()
    value = int(digest[:8], 16) / 0xFFFFFFFF
    return value < _HOLDOUT_RATIO


def build_eval_split(
    records: tuple[GoalRecord, ...] | list[GoalRecord],
    *,
    task_id: str,
    label_basis_mix: dict[str, int] | None = None,
) -> dict[str, Any]:
    """按 session_id 整组冻结留出集。"""
    included = [record for record in records if record.filter_status == "included"]
    eval_ids: list[str] = []
    eval_sessions: set[str] = set()
    per_task_type: dict[str, dict[str, int]] = {}
    for record in included:
        trajectory = record.trajectory
        task_type = record.decision.task_type
        bucket = per_task_type.setdefault(task_type, {"eval": 0, "train": 0})
        if _holdout(trajectory.session_id, task_id):
            eval_ids.append(trajectory.traj_id)
            eval_sessions.add(trajectory.session_id)
            bucket["eval"] += 1
        else:
            bucket["train"] += 1
    payload = {
        "set_id": f"eval-{_digest({'task_id': task_id, 'rule': 'session-hash-30'})[:12]}",
        "group_by": "session_id",
        "rule": "sha256('{task_id}|{session_id}') 映射到 [0,1)，< 0.3 进留出集",
        "eval_ids": sorted(eval_ids),
        "eval_session_ids": sorted(eval_sessions),
        "per_task_type": per_task_type,
        "label_basis_mix": label_basis_mix
        or {"verifier": 0, "attestation": 0, "rule": 0, "rubric": 0},
        "coverage_gap": sorted(
            task_type
            for task_type, counts in per_task_type.items()
            if counts["eval"] == 0 or counts["train"] == 0
        ),
    }
    payload["sha256"] = _digest(payload)
    return payload


def write_eval_split(path: str | Path, split: dict[str, Any]) -> None:
    """原子写出 `eval_split.json`。"""
    _write_json(path, split)
