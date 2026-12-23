"""受管模型请求的输入预算、证据优先顺序与受限输出校验。"""

from __future__ import annotations

import json
from dataclasses import replace
from typing import Any

import pytest
from ghrah_evolution.domain.model_output import (
    MAX_MODEL_OUTPUT_BYTES,
    ProposalOutputError,
    parse_model_proposals,
)
from ghrah_evolution.domain.model_request import (
    ModelInputTooLarge,
    build_model_request,
)
from ghrah_evolution.domain.models import TargetRef, canonical_bytes
from ghrah_evolution.domain.policies import ASSISTED_V1

TARGET = TargetRef("ability-version-001", "sha256:" + "a" * 64, "skills/demo/SKILL.md")
BASELINE = "---\nname: demo\ndescription: Demo.\n---\n\n# Demo\n\n先读文件。\n".encode()


def output(**overrides: Any) -> dict[str, Any]:
    """返回一份最短合法模型输出，再叠加工人指定的覆盖字段。"""
    value: dict[str, Any] = {
        "proposals": [
            {
                "key": "read-first",
                "diagnosis": "先读文件",
                "evidence_seqs": [2],
                "changes": [{"op": "append_guidance", "items": [" 先阅读仓库文件。 "]}],
            }
        ]
    }
    value.update(overrides)
    return value


def test_valid_model_output_is_normalized_into_candidate_proposals() -> None:
    """合法输出去除说明和指引的首尾空白，并标记真实生成器。"""
    parsed = parse_model_proposals(
        json.dumps(output(), ensure_ascii=False), allowed_seqs={2}, generator="model.v1"
    )
    assert parsed == [
        {
            "key": "read-first",
            "generator": "model.v1",
            "diagnosis": "先读文件",
            "evidence_seqs": [2],
            "draft": {"changes": [{"op": "append_guidance", "items": ["先阅读仓库文件。"]}]},
        }
    ]


def test_empty_proposals_is_valid_and_has_no_candidates() -> None:
    """模型明确表示没有可靠提议时是合法成功，不是解析失败。"""
    assert parse_model_proposals('{"proposals":[]}', allowed_seqs=set(), generator="model.v1") == []


@pytest.mark.parametrize(
    "text",
    ["", " ", "not-json", '{"proposals":[],"proposals":[]}', '{"proposals":[]} trailing'],
)
def test_invalid_json_or_duplicate_keys_rejects_whole_output(text: str) -> None:
    """非 JSON、重复键和尾随内容不得被部分接受。"""
    with pytest.raises(ProposalOutputError):
        parse_model_proposals(text, allowed_seqs={2}, generator="model.v1")


@pytest.mark.parametrize(
    "mutate",
    [
        lambda v: v.update(extra=True),
        lambda v: v["proposals"][0].update(extra=True),
        lambda v: v["proposals"][0].update(key="Bad Key"),
        lambda v: v["proposals"][0].update(key="x" * 25),
        lambda v: v["proposals"][0].update(diagnosis=""),
        lambda v: v["proposals"][0].update(diagnosis="x" * 2001),
        lambda v: v["proposals"][0].update(evidence_seqs=[]),
        lambda v: v["proposals"][0].update(evidence_seqs=[True]),
        lambda v: v["proposals"][0].update(evidence_seqs=[3]),
        lambda v: v["proposals"][0].update(evidence_seqs=[2, 2]),
        lambda v: v["proposals"][0].update(changes=[]),
        lambda v: v["proposals"][0].update(
            changes=[
                {"op": "set_description", "value": "x"},
                {"op": "set_description", "value": "y"},
            ]
        ),
        lambda v: v["proposals"][0].update(changes=[{"op": "delete", "value": "x"}]),
        lambda v: v["proposals"][0].update(changes=[{"op": "set_description", "value": " "}]),
        lambda v: v["proposals"][0].update(changes=[{"op": "set_description"}]),
        lambda v: v["proposals"][0].update(
            changes=[{"op": "append_guidance", "items": ["line1\nline2"]}]
        ),
        lambda v: v["proposals"][0].update(changes=[{"op": "append_guidance", "items": []}]),
        lambda v: v["proposals"][0].update(changes=[{"op": "append_guidance", "items": ["x"] * 6}]),
        lambda v: v["proposals"][0].update(changes=[{"op": "append_guidance", "items": [" "]}]),
    ],
)
def test_schema_violation_rejects_entire_batch(mutate: Any) -> None:
    """任一字段越界、未知字段或非法操作都整份拒绝。"""
    value = output()
    mutate(value)
    with pytest.raises(ProposalOutputError):
        parse_model_proposals(json.dumps(value), allowed_seqs={2}, generator="model.v1")


def test_duplicate_proposal_keys_and_oversized_output_rejected() -> None:
    """同一响应 key 唯一，硬字节预算先于解析生效。"""
    value = output()
    value["proposals"].append(dict(value["proposals"][0]))
    with pytest.raises(ProposalOutputError):
        parse_model_proposals(json.dumps(value), allowed_seqs={2}, generator="model.v1")
    with pytest.raises(ProposalOutputError):
        parse_model_proposals(
            " " * (MAX_MODEL_OUTPUT_BYTES + 1), allowed_seqs={2}, generator="model.v1"
        )


def test_model_request_is_flat_bounded_and_contains_full_target_and_redacted_evidence() -> None:
    """默认预算送完整目标、全部有界证据与已供给单元，并携带固定 schema。"""
    items = [
        {"seq": number, "kind": "message", "role": "user", "text": f"证据 {number}"}
        for number in range(1, 4)
    ]
    units = [
        {
            "kind": "user_correction",
            "target": True,
            "target_member": TARGET.member,
            "evidence_seqs": [2, 3],
            "payload": {"correction_seq": 3},
        }
    ]
    plan = build_model_request(ASSISTED_V1, TARGET, BASELINE, items, units)
    request = plan.request
    assert set(request) == {
        "purpose",
        "system_prompt",
        "user_content",
        "response_schema",
        "max_output_tokens",
        "timeout_seconds",
    }
    assert request["purpose"] == "evolution.propose.v1"
    assert request["max_output_tokens"] == 4500 and request["timeout_seconds"] == 180
    payload = json.loads(request["user_content"])
    assert payload["target"]["text"] == BASELINE.decode()
    assert payload["target"]["sha256"] == TARGET.digest
    assert [item["seq"] for item in payload["evidence"]] == [1, 2, 3]
    assert payload["units"] == units
    assert plan.modeled_seqs == (1, 2, 3) and plan.evidence_truncated is False
    assert len(canonical_bytes(request)) <= ASSISTED_V1.max_model_input_bytes


def test_tight_budget_prioritizes_targeted_correction_neighbourhood_and_never_drops_target() -> (
    None
):
    """预算不足时保留完整目标，先选目标纠正附近证据，并如实标记截断。"""
    baseline = build_model_request(ASSISTED_V1, TARGET, BASELINE, [], [])
    base_size = len(canonical_bytes(baseline.request))
    items = [
        {"seq": number, "kind": "message", "role": "user", "text": "证据" * 250}
        for number in range(1, 31)
    ]
    units = [
        {
            "kind": "user_correction",
            "target": True,
            "target_member": TARGET.member,
            "evidence_seqs": [15, 16],
            "payload": {"correction_seq": 16},
        }
    ]
    policy = replace(ASSISTED_V1, max_model_input_bytes=base_size + 1800)
    plan = build_model_request(policy, TARGET, BASELINE, items, units)
    assert plan.evidence_truncated is True
    assert plan.modeled_seqs and set(plan.modeled_seqs) <= {14, 15, 16}
    assert len(plan.modeled_seqs) < 30
    payload = json.loads(plan.request["user_content"])
    assert payload["target"]["text"] == BASELINE.decode()
    assert [item["seq"] for item in payload["evidence"]] == list(plan.modeled_seqs)
    assert payload["units"] == []  # 依赖的 15、16 两证据尚未全部送入时不带该单元
    assert len(canonical_bytes(plan.request)) <= policy.max_model_input_bytes


def test_oversized_or_non_utf8_target_fails_closed() -> None:
    """目标本身无法整体放入预算或不是 UTF-8 时必须降级而非截断目标。"""
    base = build_model_request(ASSISTED_V1, TARGET, BASELINE, [], [])
    policy = replace(ASSISTED_V1, max_model_input_bytes=len(canonical_bytes(base.request)) - 1)
    with pytest.raises(ModelInputTooLarge):
        build_model_request(policy, TARGET, BASELINE, [], [])
    with pytest.raises(ModelInputTooLarge):
        build_model_request(ASSISTED_V1, TARGET, b"\xff\xfe", [], [])
