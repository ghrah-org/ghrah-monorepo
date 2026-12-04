# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""T2 参与分析与留出集冻结的验收测试。"""

from __future__ import annotations

from pathlib import Path

from ghrah.subject.evolution.core import (
    AbilityUse,
    GoalDecision,
    GoalRecord,
    MemberBase,
    MemberUse,
    Segment,
    SessionTrajectory,
    TranscriptLine,
    build_eval_split,
    build_participation,
    write_eval_split,
    write_participation,
)


def _trajectory(
    traj_id: str,
    *,
    session_id: str,
    loaded: int = 0,
    called: int = 0,
    failed: int = 0,
) -> SessionTrajectory:
    return SessionTrajectory(
        traj_id=traj_id,
        session_id=session_id,
        branch_id="b1",
        started_at="2026-11-26T00:00:00+00:00",
        ended_at="2026-11-26T00:00:01+00:00",
        turn_count=1,
        model="test-model",
        terminated_by="user_end",
        task_summary="demo",
        transcript=(TranscriptLine(turn=1, role="user", content="demo"),),
        segments=(Segment(index=1, start_turn=1, end_turn=1),),
        abilities=(
            AbilityUse(
                full_name="ghrah.core",
                version="0.1.0",
                version_digest="sha256:core",
                members=(
                    MemberUse(
                        key="demo_skill",
                        type="skill",
                        loaded_turns=tuple(range(1, loaded + 1)),
                        called=called,
                        failed=failed,
                    ),
                    MemberUse(
                        key="demo_op",
                        type="operation",
                        called=called,
                    ),
                ),
            ),
        ),
    )


def _record(trajectory: SessionTrajectory) -> GoalRecord:
    decision = GoalDecision(
        relevant=True,
        main_goal="demo",
        task_type="qa",
        confidence="high",
    )
    return GoalRecord(trajectory=trajectory, decision=decision, filter_status="included")


def test_participation_counts_and_statuses(tmp_path: Path) -> None:
    trajectories = [
        _trajectory("t1", session_id="s1", loaded=1, called=2, failed=1),
        _trajectory("t2", session_id="s2", loaded=0, called=1),
    ]
    report = build_participation(
        trajectories,
        task_id="task-1",
        ability_full_name="ghrah.core",
        base_members=(
            MemberBase(key="demo_skill", type="skill", sha256="sha256:skill"),
            MemberBase(key="demo_op", type="operation", sha256="sha256:op"),
            MemberBase(key="demo_mcp", type="mcp", sha256="sha256:mcp"),
            MemberBase(key="demo_kernel", type="kernel", sha256="sha256:kernel"),
        ),
    )
    members = {item["key"]: item for item in report["members"]}
    assert members["demo_skill"]["participating_trajectories"] == 2
    assert members["demo_skill"]["evidence"]["called"] == 3
    assert members["demo_skill"]["evidence"]["failed"] == 1
    assert members["demo_skill"]["confidence"] == "high"
    assert members["demo_skill"]["subtask_id"] == "task-1:demo_skill"
    assert members["demo_op"]["status"] == "pending_code_track"
    assert members["demo_mcp"]["status"] == "external_mcp"
    assert members["demo_kernel"]["status"] == "kernel_immutable"
    assert report["summary"]["evolvable"] == 1
    write_participation(tmp_path / "participation.json", report)
    assert (tmp_path / "participation.json").is_file()


def test_eval_split_groups_sessions_and_is_deterministic(tmp_path: Path) -> None:
    records = [
        _record(_trajectory("t1", session_id="s1")),
        _record(_trajectory("t2", session_id="s1")),
        _record(_trajectory("t3", session_id="s2")),
        _record(_trajectory("t4", session_id="s3")),
        _record(_trajectory("t5", session_id="s4")),
    ]
    first = build_eval_split(records, task_id="task-1")
    second = build_eval_split(records, task_id="task-1")
    assert first == second
    assert first["group_by"] == "session_id"
    assert first["sha256"] == first["sha256"]
    eval_sessions = set(first["eval_session_ids"])
    for record in records:
        if record.trajectory.session_id in eval_sessions:
            assert record.trajectory.traj_id in first["eval_ids"]
    assert set(first["eval_ids"]).issubset({record.trajectory.traj_id for record in records})
    write_eval_split(tmp_path / "eval_split.json", first)
    assert (tmp_path / "eval_split.json").is_file()
