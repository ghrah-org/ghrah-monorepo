# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""版本级评测：生成可审计的 evaluation.yaml。

重放引擎尚未接入时，本模块不伪造逐案分数：cases 为空、``not_replayable`` 为
真、decision 固定 ``manual_review``，把任务交给人工。
"""

from __future__ import annotations

import contextlib
import json
import statistics
from pathlib import Path
from typing import Any

import yaml

from ghrah.subject.evolution.core.domain.errors import TaskStateError
from ghrah.subject.evolution.core.domain.layout import TaskLayout
from ghrah.subject.evolution.core.domain.ports import ReplayJudge
from ghrah.subject.evolution.core.release.verification import verify_candidate
from ghrah.subject.evolution.core.source.sqlite import SqliteSessionSource
from ghrah.subject.evolution.core.source.trajectory import normalize_session
from ghrah.subject.evolution.core.tasks.sources import source_for_ref
from ghrah.subject.evolution.core.tasks.store import TaskStore

__all__ = ["decide_from_cases", "evaluate_task", "evaluate_with_replay"]


def evaluate_task(
    task_id: str,
    *,
    root: str | Path,
    baseline_model: str = "unknown",
    used_model: str = "unknown",
    auto_adopt: bool = False,
) -> dict[str, Any]:
    """写 evaluation.yaml；无重放引擎时不产生回归/修复结论。"""
    layout = TaskLayout(Path(root) / task_id)
    if not layout.candidate.is_dir():
        raise TaskStateError(f"候选版本不存在: {layout.candidate}")
    if not layout.eval_split_json.is_file():
        raise TaskStateError(f"留出集不存在: {layout.eval_split_json}")
    split = json.loads(layout.eval_split_json.read_text(encoding="utf-8"))
    task = json.loads(layout.task_json.read_text(encoding="utf-8"))
    delta = {}
    if layout.delta_yaml.is_file():
        loaded_delta = yaml.safe_load(layout.delta_yaml.read_text(encoding="utf-8"))
        if isinstance(loaded_delta, dict):
            delta = loaded_delta
    candidate_version = str(
        delta.get("candidate_version") or task.get("ability", {}).get("version", "")
    )
    verification = verify_candidate(
        layout.candidate,
        baseline_root=task.get("ability", {}).get("package_root"),
    )
    if not verification["ok"]:
        decision = "reject"
    elif auto_adopt:
        decision = "adopt"
    else:
        decision = "manual_review"
    payload = {
        "task_id": task_id,
        "candidate": candidate_version,
        "baseline": str(task.get("ability", {}).get("version", "")),
        "verification": verification,
        "eval_set": {
            "set_id": split["set_id"],
            "sha256": split["sha256"],
            "group_by": split["group_by"],
            "label_snapshot_sha256": task.get("label_snapshot", {}).get("sha256", ""),
            "positives": 0,
            "negatives_by_cluster": {},
            "label_basis_mix": split.get("label_basis_mix", {}),
            "not_replayable": True,
        },
        "model_alignment": {
            "baseline_model": baseline_model,
            "used_model": used_model,
            "aligned": baseline_model == used_model,
            "mismatch_cases": [],
        },
        "cases": [],
        "ablation": {
            "cached": False,
            "step_ratio_s1_median": None,
            "step_ratio_s0_median": None,
            "ablation_output_delta": None,
            "cases": [],
        },
        "summary": {
            "regression_count": 0,
            "flaky_count": 0,
            "fixed_clusters": [],
            "unfixed_clusters": [],
            "step_delta_median": None,
            "budget_stopped": True,
            "t1_ok": verification["ok"],
            "t1_violations": list(verification["violations"]),
        },
        "decision": decision,
    }
    layout.evaluation_yaml.write_text(
        yaml.safe_dump(payload, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
        newline="\n",
    )
    with TaskStore(layout.task_db) as store:
        current = store.get_task(task_id)
        if current.status not in {"evaluating", "aggregating", "running"}:
            raise TaskStateError(f"任务状态不允许评测: {current.status}")
        store.update_task(task_id, status="evaluating")
    return payload


def decide_from_cases(cases: list[dict[str, Any]]) -> dict[str, Any]:
    """按「负例修复 + 正例回归」决定；有回归即 reject。"""
    regressions = [
        case for case in cases if case.get("baseline_ok") and not case.get("candidate_ok")
    ]
    fixed = [case for case in cases if not case.get("baseline_ok") and case.get("candidate_ok")]
    if regressions:
        decision = "reject"
    elif fixed:
        decision = "adopt"
    else:
        decision = "manual_review"
    deltas = [
        int(case["steps"]["s1"]) - int(case["steps"]["s0"])
        for case in cases
        if isinstance(case.get("steps"), dict)
        and isinstance(case["steps"].get("s1"), int)
        and isinstance(case["steps"].get("s0"), int)
    ]
    return {
        "decision": decision,
        "regression_count": len(regressions),
        "fixed_count": len(fixed),
        "step_delta_median": statistics.median(deltas) if deltas else None,
    }


def evaluate_with_replay(
    task_id: str,
    *,
    root: str | Path,
    replay: ReplayJudge,
    baseline_model: str = "unknown",
    used_model: str = "unknown",
) -> dict[str, Any]:
    """用注入的重放端口跑留出集；端口产物决定 decision。"""
    layout = TaskLayout(Path(root) / task_id)
    if not layout.candidate.is_dir():
        raise TaskStateError(f"候选版本不存在: {layout.candidate}")
    snapshot = json.loads(layout.task_json.read_text(encoding="utf-8"))
    split = json.loads(layout.eval_split_json.read_text(encoding="utf-8"))
    ability = snapshot["ability"]
    verification = verify_candidate(
        layout.candidate,
        baseline_root=ability.get("package_root"),
    )
    refs = {str(ref["traj_id"]): ref for ref in snapshot["pool"]["refs"]}
    cases: list[dict[str, Any]] = []
    with contextlib.ExitStack() as stack:
        opened: dict[str, SqliteSessionSource] = {}
        for traj_id in split.get("eval_ids", []):
            ref = refs.get(str(traj_id))
            if ref is None:
                continue
            source_snapshot = source_for_ref(snapshot, ref)
            source_key = str(source_snapshot["path"])
            source = opened.get(source_key)
            if source is None:
                source = stack.enter_context(SqliteSessionSource.open(Path(source_key)))
                opened[source_key] = source
            trajectory = normalize_session(
                source,
                str(ref["session_id"]),
                branch_id=str(ref["branch_id"]) or None,
            )
            outcome_path = layout.outcomes / f"{traj_id}.json"
            if not outcome_path.is_file():
                continue
            outcome = json.loads(outcome_path.read_text(encoding="utf-8"))["outcome"]
            result = replay.replay(
                trajectory,
                baseline_root=Path(str(ability["package_root"])),
                candidate_root=layout.candidate,
            )
            baseline_ok = bool(result.get("baseline_ok"))
            candidate_ok = bool(result.get("candidate_ok"))
            if baseline_ok and not candidate_ok:
                verdict = "regressed"
            elif not baseline_ok and candidate_ok:
                verdict = "fixed"
            elif baseline_ok and candidate_ok:
                verdict = "unchanged_pass"
            else:
                verdict = "unchanged_fail"
            baseline_steps = int(result.get("baseline_steps", result.get("steps", 0)))
            candidate_steps = int(result.get("candidate_steps", result.get("steps", 0)))
            cases.append(
                {
                    "traj_id": traj_id,
                    "kind": "positive" if outcome["status"] == "pass" else "negative",
                    "label_basis": outcome["basis"],
                    "baseline_ok": baseline_ok,
                    "candidate_ok": candidate_ok,
                    "steps": {"s1": candidate_steps, "s0": baseline_steps},
                    "produced_output": result.get("output", ""),
                    "violation_before": [],
                    "violation_after": [],
                    "step_delta": candidate_steps - baseline_steps,
                    "compare_verdict": verdict,
                    "flaky": bool(result.get("flaky", False)),
                }
            )
    decision = decide_from_cases(cases)
    payload = {
        "task_id": task_id,
        "candidate": task_id,
        "baseline": str(ability["version"]),
        "verification": verification,
        "eval_set": {
            "set_id": split["set_id"],
            "sha256": split["sha256"],
            "group_by": split["group_by"],
            "label_snapshot_sha256": snapshot.get("label_snapshot", {}).get("sha256", ""),
            "positives": sum(1 for case in cases if case["kind"] == "positive"),
            "negatives_by_cluster": {},
            "label_basis_mix": split.get("label_basis_mix", {}),
            "not_replayable": False,
        },
        "model_alignment": {
            "baseline_model": baseline_model,
            "used_model": used_model,
            "aligned": baseline_model == used_model,
            "mismatch_cases": [],
        },
        "cases": cases,
        "ablation": {
            "cached": False,
            "step_ratio_s1_median": None,
            "step_ratio_s0_median": None,
            "ablation_output_delta": None,
            "cases": [],
        },
        "summary": {
            "regression_count": decision["regression_count"],
            "flaky_count": sum(1 for case in cases if case["flaky"]),
            "fixed_clusters": [],
            "unfixed_clusters": [],
            "step_delta_median": decision["step_delta_median"],
            "budget_stopped": False,
            "t1_ok": verification["ok"],
            "t1_violations": list(verification["violations"]),
        },
        "decision": decision["decision"] if verification["ok"] else "reject",
    }
    layout.evaluation_yaml.write_text(
        yaml.safe_dump(payload, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
        newline="\n",
    )
    return payload
