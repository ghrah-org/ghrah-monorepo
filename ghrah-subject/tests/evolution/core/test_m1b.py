# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""M1B P0 端口与 excluded 审计的最小验收测试。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from ghrah.subject.evolution.core import (
    CallableGoalJudge,
    GoalDecision,
    GoalDecisionError,
    GoalJudgeError,
    PackageWriteError,
    Segment,
    SessionTrajectory,
    StaticGoalJudge,
    TranscriptLine,
    identify_goals,
)


def _trajectory(
    traj_id: str,
    *,
    with_user: bool = True,
    session_id: str = "s1",
) -> SessionTrajectory:
    lines = (TranscriptLine(turn=1, role="user", content="搜索鸣潮最新版本"),) if with_user else ()
    segments = (
        Segment(index=1, start_turn=1, end_turn=1, message_id="m1", kind="task")
        if with_user
        else ()
    )
    return SessionTrajectory(
        traj_id=traj_id,
        session_id=session_id,
        branch_id="b1",
        started_at="2026-11-24T07:00:00+00:00",
        ended_at="2026-11-24T07:00:01+00:00",
        turn_count=1 if with_user else 0,
        model="test-model",
        terminated_by="user_end",
        task_summary="搜索鸣潮最新版本" if with_user else "",
        transcript=tuple(lines),
        segments=segments,
    )


def _decision(
    *,
    relevant: bool,
    confidence: str,
    reason: str | None = None,
    main_goal: str = "搜索鸣潮最新版本",
) -> GoalDecision:
    return GoalDecision(
        relevant=relevant,
        main_goal=main_goal,
        task_type="retrieval" if relevant else "other",
        confidence=confidence,
        reason=reason,
        evidence_turns=(1,),
        rationale="test",
        model="test-model",
        prompt_version="P0-v1",
    )


def test_relevant_goal_is_included_and_goal_json_written(tmp_path: Path) -> None:
    trajectory = _trajectory("t1")
    trajectory_root = tmp_path / "trajectories"
    (trajectory_root / "t1").mkdir(parents=True)
    audit_root = tmp_path / "ingest"
    report = identify_goals(
        [trajectory],
        StaticGoalJudge({"t1": _decision(relevant=True, confidence="high")}),
        trajectory_root=trajectory_root,
        audit_root=audit_root,
    )
    assert report.total == 1
    assert len(report.included) == 1
    assert report.status == "ok"
    goal = json.loads((trajectory_root / "t1" / "goal.json").read_text(encoding="utf-8"))
    assert goal["main_goal"] == "搜索鸣潮最新版本"
    assert goal["task_type"] == "retrieval"
    assert goal["filter_status"] == "included"
    assert (audit_root / "relevance.jsonl").is_file()
    assert (audit_root / "excluded.jsonl").is_file()
    summary = json.loads((audit_root / "goal_report.json").read_text(encoding="utf-8"))
    assert summary["included"] == 1
    assert summary["excluded"] == 0
    assert summary["status"] == "ok"


def test_high_confidence_irrelevant_is_excluded(tmp_path: Path) -> None:
    trajectory = _trajectory("t2")
    trajectory_root = tmp_path / "trajectories"
    (trajectory_root / "t2").mkdir(parents=True)
    report = identify_goals(
        [trajectory],
        StaticGoalJudge({"t2": _decision(relevant=False, confidence="high", reason="small_talk")}),
        trajectory_root=trajectory_root,
        audit_root=tmp_path / "ingest",
    )
    assert len(report.excluded) == 1
    assert report.excluded[0].decision.reason == "small_talk"
    assert report.status == "no_included"
    assert report.error_code == "E-CFG-002"
    goal = json.loads((trajectory_root / "t2" / "goal.json").read_text(encoding="utf-8"))
    assert goal["filter_status"] == "excluded"
    excluded_lines = (tmp_path / "ingest" / "excluded.jsonl").read_text(encoding="utf-8")
    assert "t2" in excluded_lines


def test_medium_confidence_irrelevant_is_needs_review_not_excluded(tmp_path: Path) -> None:
    trajectory = _trajectory("t3")
    report = identify_goals(
        [trajectory],
        StaticGoalJudge(
            {"t3": _decision(relevant=False, confidence="medium", reason="small_talk")}
        ),
    )
    assert len(report.needs_review) == 1
    assert report.excluded == ()
    assert report.needs_review[0].filter_status == "needs_review"


def test_empty_session_is_excluded_without_calling_judge(tmp_path: Path) -> None:
    trajectory = _trajectory("t4", with_user=False)
    report = identify_goals([trajectory], StaticGoalJudge({}))
    assert len(report.excluded) == 1
    assert report.excluded[0].decision.reason == "no_task"
    assert report.excluded[0].decision.confidence == "high"


def test_judge_error_becomes_needs_review(tmp_path: Path) -> None:
    trajectory = _trajectory("t5")

    def fail(_: SessionTrajectory) -> GoalDecision:
        raise GoalJudgeError("model unavailable")

    report = identify_goals([trajectory], CallableGoalJudge(fail))
    assert len(report.needs_review) == 1
    assert report.excluded == ()
    assert report.needs_review[0].decision.reason == "other"


def test_exclude_ratio_over_threshold_marks_manual_review(tmp_path: Path) -> None:
    trajectories = [_trajectory(f"t{index}") for index in range(6)]
    decisions = {
        trajectory.traj_id: _decision(relevant=True, confidence="high")
        for trajectory in trajectories
    }
    decisions["t1"] = _decision(relevant=False, confidence="high", reason="small_talk")
    decisions["t2"] = _decision(relevant=False, confidence="high", reason="small_talk")
    decisions["t3"] = _decision(relevant=False, confidence="high", reason="small_talk")
    decisions["t4"] = _decision(relevant=False, confidence="high", reason="small_talk")
    decisions["t5"] = _decision(relevant=False, confidence="high", reason="small_talk")
    report = identify_goals(trajectories, StaticGoalJudge(decisions))
    assert report.excluded_ratio == 0.8333
    assert report.status == "manual_review"
    assert report.error_code == "E-FILTER-001"


def test_invalid_threshold_rejected() -> None:
    with pytest.raises(GoalDecisionError):
        identify_goals([], StaticGoalJudge({}), exclude_ratio_threshold=1.5)


def test_goal_json_requires_existing_package(tmp_path: Path) -> None:
    trajectory = _trajectory("t6")
    with pytest.raises(PackageWriteError):
        identify_goals(
            [trajectory],
            StaticGoalJudge({"t6": _decision(relevant=True, confidence="high")}),
            trajectory_root=tmp_path / "missing",
        )
