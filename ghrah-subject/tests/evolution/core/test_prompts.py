# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""P2/P3/P10 提示词组装、解析与同步模型适配器测试。"""

from __future__ import annotations

import json

import pytest

from ghrah.subject.evolution.core import (
    CallableCompletion,
    ModelAuxJudge,
    ModelMemberJudge,
    ModelPatchJudge,
    ModelPatchReducer,
    ModelRubricJudge,
    Outcome,
    Patch,
    PromptError,
    Segment,
    SessionTrajectory,
    TranscriptLine,
    parse_aux_payload,
    parse_member_extraction,
    parse_patch_proposals,
    parse_reduced_patches,
    parse_rubric_verdict,
)


def _trajectory() -> SessionTrajectory:
    return SessionTrajectory(
        traj_id="t1",
        session_id="s1",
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
    )


def _outcome(status: str) -> Outcome:
    return Outcome(status=status, basis="attestation", confidence="high")


def test_model_member_judge_parses_failure() -> None:
    captured: dict[str, str] = {}

    def complete(system: str, user: str) -> str:
        captured["system"] = system
        captured["user"] = user
        return json.dumps(
            {
                "failure_causes": [
                    {
                        "title": "缺少校验",
                        "content": "调用前没有检查入参",
                        "evidence_turns": [1],
                        "confidence": "high",
                        "verified_by": "attestation",
                    }
                ],
                "failure_memory": [
                    {"title": "先校验", "content": "调用前校验入参", "evidence_turns": [1]}
                ],
                "out_of_scope": [],
                "scope_note": "ok",
            },
            ensure_ascii=False,
        )

    judge = ModelMemberJudge(CallableCompletion(complete), model="m1")
    extraction = judge.analyze_failure(
        _trajectory(), "demo", _outcome("fail"), member_text="member body"
    )
    assert extraction.role == "failure"
    assert extraction.failure_causes[0]["title"] == "缺少校验"
    assert "member body" in captured["user"]
    assert "failure-analysis agent" in captured["system"]


def test_model_member_judge_parses_success() -> None:
    def complete(system: str, user: str) -> str:
        return json.dumps(
            {
                "lean_path": [{"turn": 1, "action": "直接调用"}],
                "success_memory": [
                    {"title": "直接调用", "content": "参数齐全时直接调用", "evidence_turns": [1]}
                ],
                "novel_knowledge": [],
                "out_of_scope": [],
            },
            ensure_ascii=False,
        )

    extraction = ModelMemberJudge(CallableCompletion(complete)).analyze_success(
        _trajectory(), "demo", _outcome("pass")
    )
    assert extraction.role == "success"
    assert extraction.success_memory[0]["title"] == "直接调用"


def test_model_patch_judge_parses_patch() -> None:
    def complete(system: str, user: str) -> str:
        return json.dumps(
            {
                "reasoning": "补一个校验",
                "patches": [
                    {
                        "file": "SKILL.md",
                        "op": "replace",
                        "before": "- old",
                        "after": "- new",
                        "rationale": "修复",
                    }
                ],
                "changelog_entries": ["校验"],
            },
            ensure_ascii=False,
        )

    patches = ModelPatchJudge(CallableCompletion(complete)).propose("demo", "# Demo", [])
    assert len(patches) == 1
    assert patches[0].before == "- old"


def test_parse_member_extraction_rejects_bad_shape() -> None:
    with pytest.raises(PromptError):
        parse_member_extraction('{"failure_causes": "x"}', role="failure")


def test_parse_patch_rejects_manifest_and_bad_create() -> None:
    with pytest.raises(PromptError):
        parse_patch_proposals(
            '{"patches":[{"file":"ability.yaml","op":"replace","before":"a","after":"b"}]}'
        )
    with pytest.raises(PromptError):
        parse_patch_proposals(
            '{"patches":[{"file":"references/x.md","op":"create","before":"a","after":"b"}]}'
        )


def test_model_patch_reducer_merges() -> None:
    def complete(system: str, user: str) -> str:
        return json.dumps(
            {
                "reasoning": "合并重复",
                "merged": [
                    {
                        "file": "SKILL.md",
                        "op": "replace",
                        "before": "- old",
                        "after": "- new",
                        "rationale": "merged",
                    }
                ],
                "rejected": [],
            },
            ensure_ascii=False,
        )

    patches = ModelPatchReducer(CallableCompletion(complete)).reduce(
        "demo",
        [Patch(file="SKILL.md", op="replace", before="- old", after="- new")],
    )
    assert len(patches) == 1
    assert patches[0].before == "- old"


def test_parse_reduced_patches_requires_merged() -> None:
    with pytest.raises(PromptError):
        parse_reduced_patches('{"patches":[]}')


def test_model_rubric_judge_and_parse() -> None:
    def complete(system: str, user: str) -> str:
        return json.dumps(
            {
                "satisfies": True,
                "dimensions": {
                    "completion": 2,
                    "correctness": 2,
                    "format": 2,
                    "instruction_following": 2,
                },
                "failure_mode": None,
                "confidence": "high",
                "evidence_turns": [1],
                "rationale": "满足要求",
            },
            ensure_ascii=False,
        )

    verdict = ModelRubricJudge(CallableCompletion(complete)).judge("demo", ["完成"], "output")
    assert verdict.satisfies is True
    assert verdict.dimensions["completion"] == 2


def test_aux_judge_p1_and_p8() -> None:
    def complete(system: str, user: str) -> str:
        if "member-adoption auditor" in system:
            return json.dumps(
                {
                    "adopted": True,
                    "adoption_evidence_turns": [1],
                    "sufficiency": "sufficient",
                    "reason": "loaded",
                }
            )
        return json.dumps(
            {
                "clusters": [
                    {
                        "label": "缺少校验",
                        "mechanism": "跳过入参检查",
                        "record_ids": ["r1"],
                        "evidence_turns": [1],
                        "representative": "r1",
                    }
                ]
            }
        )

    judge = ModelAuxJudge(CallableCompletion(complete))
    assert judge.adopt({"traj_id": "t1"})["adopted"] is True
    assert judge.clusters({"records": []})["clusters"][0]["label"] == "缺少校验"


def test_parse_aux_rejects_missing_fields() -> None:
    with pytest.raises(PromptError):
        parse_aux_payload("P1", '{"adopted": true}')


def test_parse_rubric_rejects_bad_dimension() -> None:
    with pytest.raises(PromptError):
        parse_rubric_verdict(
            '{"satisfies": true, "dimensions": {"completion": 3, '
            '"correctness": 1, "format": 1, "instruction_following": 1}, '
            '"confidence": "high", "evidence_turns": []}'
        )
