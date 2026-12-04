# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""M3a 会话级 outcome 规则与结论写出的验收测试。"""

from __future__ import annotations

import json
from pathlib import Path

from ghrah.subject.evolution.core import (
    GoalDecision,
    GoalFilterReport,
    GoalRecord,
    Segment,
    SessionTrajectory,
    TranscriptLine,
    derive_outcome,
    derive_outcomes,
)


def _trajectory(
    traj_id: str,
    *,
    signals: dict[str, object] | None = None,
    terminated_by: str = "user_end",
    feedback: dict[str, object] | None = None,
) -> SessionTrajectory:
    return SessionTrajectory(
        traj_id=traj_id,
        session_id=f"session-{traj_id}",
        branch_id="b1",
        started_at="2026-11-24T07:00:00+00:00",
        ended_at="2026-11-24T07:00:01+00:00",
        turn_count=1,
        model="test-model",
        terminated_by=terminated_by,
        task_summary="搜索鸣潮最新版本",
        transcript=(
            TranscriptLine(turn=1, role="user", content="搜索鸣潮最新版本"),
            TranscriptLine(turn=1, role="assistant", content="找到 2 条结果。"),
        ),
        segments=(
            Segment(
                index=1,
                start_turn=1,
                end_turn=1,
                kind="task",
                feedback=feedback,
            ),
        ),
        signals=signals
        or {
            "downstream_ok": None,
            "explicit_positive": False,
            "explicit_negative": False,
            "rework_count": 0,
            "tool_error_count": 0,
            "adopted_hint": None,
        },
    )


def _record(
    trajectory: SessionTrajectory,
    filter_status: str = "included",
) -> GoalRecord:
    decision = GoalDecision(
        relevant=True,
        main_goal="搜索鸣潮最新版本",
        task_type="retrieval",
        confidence="high",
    )
    return GoalRecord(trajectory=trajectory, decision=decision, filter_status=filter_status)


def test_explicit_negative_fails() -> None:
    outcome = derive_outcome(_trajectory("t1", signals={"explicit_negative": True}))
    assert outcome.status == "fail"
    assert outcome.basis == "attestation"
    assert outcome.confidence == "high"
    assert outcome.failure_mode == "rejected"


def test_high_confidence_correction_fails() -> None:
    outcome = derive_outcome(
        _trajectory(
            "t2",
            feedback={
                "relation": "correction",
                "confidence": "high",
                "evidence_turns": [1],
            },
        )
    )
    assert outcome.status == "fail"
    assert outcome.basis == "attestation"
    assert outcome.failure_mode == "rejected"


def test_acceptance_passes() -> None:
    outcome = derive_outcome(
        _trajectory(
            "t3",
            feedback={
                "relation": "acceptance",
                "confidence": "high",
                "evidence_turns": [1],
            },
        )
    )
    assert outcome.status == "pass"
    assert outcome.basis == "attestation"
    assert outcome.confidence == "medium"


def test_clarification_does_not_fail() -> None:
    outcome = derive_outcome(
        _trajectory(
            "t4",
            signals={"explicit_positive": True},
            feedback={
                "relation": "clarification",
                "confidence": "high",
                "evidence_turns": [1],
            },
        )
    )
    assert outcome.status == "pass"


def test_error_termination_is_incomplete() -> None:
    outcome = derive_outcome(_trajectory("t5", terminated_by="error"))
    assert outcome.status == "fail"
    assert outcome.basis == "rule"
    assert outcome.failure_mode == "incomplete"


def test_conflicting_attestation_is_unknown() -> None:
    outcome = derive_outcome(
        _trajectory(
            "t6",
            signals={"explicit_positive": True, "explicit_negative": True},
        )
    )
    assert outcome.status == "unknown"
    assert outcome.conflict is True


def test_no_evidence_is_unknown() -> None:
    outcome = derive_outcome(_trajectory("t7"))
    assert outcome.status == "unknown"
    assert outcome.basis == "none"


def test_derive_outcomes_only_included_and_writes(tmp_path: Path) -> None:
    included = _record(_trajectory("t8", signals={"explicit_negative": True}))
    excluded = _record(_trajectory("t9"), filter_status="excluded")
    report = GoalFilterReport(
        records=(included, excluded),
        excluded_ratio=0.5,
        threshold=0.8,
        status="ok",
        error_code=None,
    )
    outcomes = derive_outcomes(report, outcome_root=tmp_path / "outcomes")
    assert len(outcomes) == 1
    assert outcomes[0].trajectory.traj_id == "t8"
    assert (tmp_path / "outcomes" / "t8.json").is_file()
    assert not (tmp_path / "outcomes" / "t9.json").exists()
    payload = json.loads((tmp_path / "outcomes" / "t8.json").read_text(encoding="utf-8"))
    assert payload["outcome"]["status"] == "fail"
    assert payload["segments"][0]["index"] == 1
