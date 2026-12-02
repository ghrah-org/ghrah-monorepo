# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""F4 成员分析纯函数与端口测试。"""

from __future__ import annotations

from ghrah.subject.evolution.core import (
    AbilityUse,
    MemberExtraction,
    MemberUse,
    Outcome,
    Segment,
    SessionTrajectory,
    StaticMemberJudge,
    TranscriptLine,
    analyze_member,
    cluster_records,
)


class _Judge:
    def analyze_failure(self, trajectory, member_key, outcome, *, member_text=""):
        return MemberExtraction(
            role="failure",
            failure_causes=(
                {
                    "title": "缺少校验",
                    "content": "调用前没有检查入参",
                    "evidence_turns": (1,),
                    "confidence": "high",
                    "verified_by": "attestation",
                },
            ),
            failure_memory=(
                {"title": "先校验", "content": "调用前校验入参", "evidence_turns": (1,)},
            ),
        )

    def analyze_success(self, trajectory, member_key, outcome, *, member_text=""):
        return MemberExtraction(
            role="success",
            lean_path=({"turn": 1, "action": "直接调用"},),
            success_memory=(
                {"title": "直接调用", "content": "参数齐全时直接调用", "evidence_turns": (1,)},
            ),
        )


def _trajectory(traj_id: str, *, called: int = 1) -> SessionTrajectory:
    return SessionTrajectory(
        traj_id=traj_id,
        session_id=f"session-{traj_id}",
        branch_id="b1",
        started_at="2026-11-26T00:00:00+00:00",
        ended_at="2026-11-26T00:00:01+00:00",
        turn_count=1,
        model="test-model",
        terminated_by="user_end",
        task_summary="demo",
        transcript=(
            TranscriptLine(turn=1, role="user", content="demo"),
            TranscriptLine(turn=1, role="assistant", content="done"),
        ),
        segments=(Segment(index=1, start_turn=1, end_turn=1),),
        abilities=(
            AbilityUse(
                full_name="ghrah.core",
                version="0.1.0",
                version_digest="sha256:core",
                members=(MemberUse(key="demo_skill", type="skill", called=called, failed=1),),
            ),
        ),
    )


def test_analyze_member_splits_failure_and_success() -> None:
    trajectories = [_trajectory("t1"), _trajectory("t2")]
    outcomes = {
        "t1": Outcome(status="fail", basis="attestation", confidence="high"),
        "t2": Outcome(status="pass", basis="attestation", confidence="medium"),
    }
    result = analyze_member(
        trajectories,
        outcomes,
        task_id="task-1",
        ability_full_name="ghrah.core",
        member_key="demo_skill",
        member_type="skill",
        member_sha256="sha256:skill",
        ability_version="0.1.0",
        judge=_Judge(),
        member_text="skill body",
        created_at="2026-11-26T02:00:00+00:00",
    )
    assert result["run"]["stats"]["failure"] == 1
    assert result["run"]["stats"]["success"] == 1
    assert result["run"]["label_mode"] == "labeled"
    assert len(result["records"]) == 2
    assert result["records"][0]["failure_memory"][0]["title"] == "先校验"
    assert result["records"][1]["success_memory"][0]["title"] == "直接调用"
    assert result["member_text_chars"] == len("skill body")


def test_analyze_member_skips_unknown_and_non_participants() -> None:
    trajectories = [_trajectory("t1"), _trajectory("t2", called=0)]
    outcomes = {
        "t1": Outcome(status="unknown", basis="none", confidence="low"),
        "t2": Outcome(status="fail", basis="attestation", confidence="high"),
    }
    result = analyze_member(
        trajectories,
        outcomes,
        task_id="task-1",
        ability_full_name="ghrah.core",
        member_key="demo_skill",
        member_type="skill",
        member_sha256="sha256:skill",
        ability_version="0.1.0",
        judge=StaticMemberJudge(),
        created_at="2026-11-26T02:00:00+00:00",
    )
    assert result["records"] == []
    assert result["run"]["stats"]["unknown"] == 1
    assert result["run"]["stats"]["skipped_not_involved"] == 1
    assert result["run"]["label_mode"] == "no_extraction"


def test_cluster_records_groups_same_failure_title() -> None:
    records = [
        {
            "record_id": "t1__demo",
            "member_key": "demo",
            "failure_causes": [{"title": "缺少校验"}],
        },
        {
            "record_id": "t2__demo",
            "member_key": "demo",
            "failure_causes": [{"title": "缺少校验"}],
        },
        {
            "record_id": "t3__demo",
            "member_key": "demo",
            "failure_causes": [{"title": "忽略超时"}],
        },
    ]
    clusters = cluster_records(records)
    assert len(clusters) == 2
    assert clusters[0]["count"] == 2
    assert clusters[0]["record_ids"] == ["t1__demo", "t2__demo"]
