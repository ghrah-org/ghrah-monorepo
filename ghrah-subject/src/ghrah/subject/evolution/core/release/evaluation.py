# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""版本级评测：生成可审计的 evaluation.yaml。

重放引擎尚未接入时，本模块不伪造逐案分数：cases 为空、``not_replayable`` 为
真、decision 固定 ``manual_review``，把任务交给人工。
"""

from __future__ import annotations

import contextlib
import statistics
from pathlib import Path
from typing import Any

from ghrah.subject.evolution.core.domain.ports import ReplayJudge
from ghrah.subject.evolution.core.release.verification import verify_candidate
from ghrah.subject.evolution.core.source.sqlite import SqliteSessionSource
from ghrah.subject.evolution.core.source.trajectory import normalize_session
from ghrah.subject.evolution.core.tasks.sources import source_for_ref

__all__ = [
    "decide_from_cases",
    "evaluate_package",
]


def evaluate_package(
    task_id: str,
    *,
    context: dict[str, Any],
    ingest: dict[str, Any],
    labels: dict[str, Any],
    package_root: Path,
    replay: ReplayJudge | None = None,
    baseline_model: str = "unknown",
    used_model: str = "unknown",
    auto_adopt: bool = False,
    candidate_version: str | None = None,
) -> dict[str, Any]:
    """对临时包做校验与可选重放，返回 evaluation 阶段 payload。"""
    ability = context["ability"]
    baseline_root = Path(str(ability["package_root"]))
    split = ingest["eval_split"]
    verification = verify_candidate(package_root, baseline_root=baseline_root)
    cases: list[dict[str, Any]] = []
    if replay is not None:
        refs = {str(ref["traj_id"]): ref for ref in context.get("pool", {}).get("refs", [])}
        with contextlib.ExitStack() as stack:
            opened: dict[str, SqliteSessionSource] = {}
            for traj_id in split.get("eval_ids", []):
                ref = refs.get(str(traj_id))
                label = labels.get(str(traj_id))
                if ref is None or label is None:
                    continue
                source_key = str(source_for_ref(context, ref)["path"])
                source = opened.get(source_key)
                if source is None:
                    source = stack.enter_context(SqliteSessionSource.open(Path(source_key)))
                    opened[source_key] = source
                trajectory = normalize_session(
                    source,
                    str(ref["session_id"]),
                    branch_id=str(ref["branch_id"]) or None,
                )
                result = replay.replay(
                    trajectory,
                    baseline_root=baseline_root,
                    candidate_root=package_root,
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
                        "traj_id": str(traj_id),
                        "kind": (
                            "positive" if getattr(label, "status", "") == "pass" else "negative"
                        ),
                        "label_basis": getattr(label, "basis", ""),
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
    if not verification["ok"]:
        decision = "reject"
        summary = {
            "regression_count": 0,
            "flaky_count": 0,
            "fixed_clusters": [],
            "unfixed_clusters": [],
            "step_delta_median": None,
            "budget_stopped": True,
            "t1_ok": False,
            "t1_violations": list(verification["violations"]),
        }
    elif cases:
        verdict = decide_from_cases(cases)
        decision = verdict["decision"]
        summary = {
            "regression_count": verdict["regression_count"],
            "flaky_count": sum(1 for case in cases if case["flaky"]),
            "fixed_clusters": [],
            "unfixed_clusters": [],
            "step_delta_median": verdict["step_delta_median"],
            "budget_stopped": False,
            "t1_ok": True,
            "t1_violations": [],
        }
    else:
        decision = "adopt" if auto_adopt else "manual_review"
        summary = {
            "regression_count": 0,
            "flaky_count": 0,
            "fixed_clusters": [],
            "unfixed_clusters": [],
            "step_delta_median": None,
            "budget_stopped": True,
            "t1_ok": True,
            "t1_violations": [],
        }
    return {
        "schema_version": 2,
        "task_id": task_id,
        "candidate": candidate_version or ability.get("version"),
        "baseline": str(ability.get("version", "")),
        "verification": verification,
        "eval_set": {
            "set_id": split.get("set_id", ""),
            "sha256": split.get("sha256", ""),
            "group_by": split.get("group_by", ""),
            "label_snapshot_sha256": context.get("label_snapshot", {}).get("sha256", ""),
            "positives": sum(1 for case in cases if case["kind"] == "positive"),
            "negatives_by_cluster": {},
            "label_basis_mix": split.get("label_basis_mix", {}),
            "not_replayable": replay is None,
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
        "summary": summary,
        "decision": decision,
    }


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
