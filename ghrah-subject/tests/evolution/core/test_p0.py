# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""P0 提示词组装、JSON 解析与完成器端口的验收测试。"""

from __future__ import annotations

import json

import pytest

from ghrah.subject.evolution.core import (
    CallableCompletion,
    GoalDecisionError,
    GoalJudgeError,
    P0Judge,
    Segment,
    SessionTrajectory,
    TranscriptLine,
    parse_p0_decision,
)


def _trajectory() -> SessionTrajectory:
    return SessionTrajectory(
        traj_id="t1",
        session_id="s1",
        branch_id="b1",
        started_at="2026-11-24T07:00:00+00:00",
        ended_at="2026-11-24T07:00:01+00:00",
        turn_count=1,
        model="test-model",
        terminated_by="user_end",
        task_summary="搜索鸣潮最新版本",
        transcript=(
            TranscriptLine(turn=1, role="user", content="搜索鸣潮最新版本"),
            TranscriptLine(turn=1, role="assistant", content="找到 2 条结果。"),
        ),
        segments=(Segment(index=1, start_turn=1, end_turn=1, kind="task"),),
    )


def _payload(**overrides: object) -> str:
    data: dict[str, object] = {
        "relevant": True,
        "main_goal": "搜索鸣潮最新版本",
        "task_type": "retrieval",
        "confidence": "high",
        "reason": None,
        "evidence_turns": [1],
        "rationale": "用户明确要求搜索",
    }
    data.update(overrides)
    return json.dumps(data, ensure_ascii=False)


def test_p0_judge_assembles_prompt_and_parses_decision() -> None:
    captured: dict[str, str] = {}

    def complete(system: str, user: str) -> str:
        captured["system"] = system
        captured["user"] = user
        return _payload()

    judge = P0Judge(CallableCompletion(complete), model="test-model")
    decision = judge.judge(_trajectory())
    assert decision.relevant is True
    assert decision.main_goal == "搜索鸣潮最新版本"
    assert decision.task_type == "retrieval"
    assert decision.model == "test-model"
    assert "session triage" in captured["system"].lower()
    assert "搜索鸣潮最新版本" in captured["user"]
    assert "<agent_log>" in captured["user"]
    assert "## [turn 1] USER" in captured["user"]


def test_p0_parser_accepts_fenced_json() -> None:
    decision = parse_p0_decision(
        "```json\n" + _payload() + "\n```",
        model="m",
        prompt_version="P0-v1",
    )
    assert decision.relevant is True
    assert decision.evidence_turns == (1,)


def test_p0_parser_rejects_invalid_json() -> None:
    with pytest.raises(GoalDecisionError):
        parse_p0_decision("not json")


def test_p0_parser_rejects_missing_fields() -> None:
    with pytest.raises(GoalDecisionError):
        parse_p0_decision('{"relevant": true}')


def test_p0_completion_failure_is_wrapped() -> None:
    def explode(system: str, user: str) -> str:
        raise RuntimeError("network down")

    with pytest.raises(GoalJudgeError):
        P0Judge(CallableCompletion(explode)).judge(_trajectory())
