"""文本顾问输入脱敏、预算与严格输出 schema 的纯领域测试。"""

from __future__ import annotations

import copy
import hashlib
import json
from typing import Any

import pytest
from ghrah_quality.domain.advisor import (
    AdvisorInput,
    AdvisorProtocolError,
    build_advisor_inputs,
    parse_advisor_reply,
    sanitize_text,
)
from ghrah_quality.domain.models import SnapshotEntry, SnapshotView
from ghrah_quality.domain.policies import REVIEWED_TEXT_V1
from ghrah_quality.domain.rules import evaluate_deterministic

INSPECTION = "01900000-0000-7000-8000-000000000002"
SUBJECT = {"kind": "ability_candidate", "id": "cand_advisor", "digest": "sha256:" + "1" * 64}
MEMBER = "skills/demo/SKILL.md"
DESCRIPTION = "处理退款申请时核对订单与政策，给出清晰、可执行且有边界和停止条件的客服回复流程。"
BODY = "# 流程\n\n1. 核对   订单。\n2. 给出答复。\n"


def _entry(path: str, description: str = DESCRIPTION, body: str = BODY) -> SnapshotEntry:
    encoded_description = json.dumps(description, ensure_ascii=False)
    raw = f"---\nname: demo\ndescription: {encoded_description}\n---\n{body}".encode()
    return SnapshotEntry(path, hashlib.sha256(raw).hexdigest(), raw)


def _snapshot(*entries: SnapshotEntry):
    from ghrah_quality.domain.models import SubjectRef

    subject = SubjectRef(**SUBJECT)
    return SnapshotView(subject, subject.digest, entries or (_entry(MEMBER),))


def _members() -> tuple[AdvisorInput, ...]:
    return (
        AdvisorInput(
            member=MEMBER,
            name="demo",
            description=DESCRIPTION.replace("核对订单", "核对 订单"),
            body=BODY,
        ),
    )


def _reply() -> dict[str, Any]:
    return {
        "summary": "目标清楚，建议补充异常订单的处理边界。",
        "findings": [
            {
                "code": "AMBIGUOUS_INSTRUCTION",
                "severity": "medium",
                "member": MEMBER,
                "section": "流程",
                "excerpt": "核对 订单。",
                "explanation": "模型意见：未说明订单缺失时的行为。",
                "suggestion": "补充异常订单的处理步骤。",
            }
        ],
    }


def _encoded(reply: dict[str, Any]) -> str:
    return json.dumps(reply, ensure_ascii=False)


@pytest.mark.parametrize(
    ("raw", "clean", "count"),
    [
        ("普通文本 sk-proj-AbCdEf123456 后续", "普通文本 [REDACTED] 后续", 1),
        ("Authorization: Bearer abcdefgh.12345", "Authorization: [REDACTED]", 1),
        (
            "前 -----BEGIN PRIVATE KEY-----\nMII-secret-body\n-----END PRIVATE KEY----- 后",
            "前 [REDACTED] 后",
            1,
        ),
        ("没有密钥的 Skill 文本", "没有密钥的 Skill 文本", 0),
    ],
)
def test_sanitize_fixed_secret_patterns(raw: str, clean: str, count: int) -> None:
    """只替换固定密钥形态，不改写普通文本。"""
    assert sanitize_text(raw) == (clean, count)


def test_build_inputs_redacts_description_and_body_and_uses_deterministic_validation() -> None:
    """请求携带已校验原文的脱敏副本，路径与摘要不包含被替换内容。"""
    description = DESCRIPTION + " 临时 Bearer abcdefgh.12345"
    secret = "sk-proj-AbCdEf123456789"
    pem = "-----BEGIN PRIVATE KEY-----\nMII-secret-body\n-----END PRIVATE KEY-----"
    snapshot = _snapshot(_entry(MEMBER, description=description, body=BODY + secret + "\n" + pem))
    outcome = evaluate_deterministic(INSPECTION, snapshot, REVIEWED_TEXT_V1)
    assert not outcome.errors
    bundle = build_advisor_inputs(
        snapshot,
        outcome.evaluated_members,
        max_text_bytes=REVIEWED_TEXT_V1.limits["max_advisor_text_bytes"],
    )
    assert bundle.complete_for_scope is True
    assert bundle.omitted_members == ()
    assert bundle.redactions == 3
    assert len(bundle.members) == 1
    item = bundle.members[0]
    assert item.name == "demo"
    assert item.truncated is False
    assert "Bearer abcdefgh.12345" not in item.description
    assert "sk-proj-AbCdEf123456789" not in item.body
    assert "MII-secret-body" not in item.body
    assert item.to_dict()["member"] == MEMBER
    assert "[REDACTED]" in item.description
    assert "[REDACTED]" in item.body
    assert "MII-secret-body" not in json.dumps([member.to_dict() for member in bundle.members])


def test_build_inputs_whole_member_budget_and_path_order() -> None:
    """下一个成员装不下时不截断它或之后的成员，并声明覆盖不完整。"""
    first, second, third = "skills/aaa/SKILL.md", "skills/bbb/SKILL.md", "skills/ccc/SKILL.md"
    snapshot = _snapshot(
        _entry(third, body="3" * 20),
        _entry(second, body="2" * 20),
        _entry(first, body="1" * 20),
    )
    exact_first = len(DESCRIPTION.encode("utf-8")) + 20
    bundle = build_advisor_inputs(snapshot, (third, first, second), max_text_bytes=exact_first)
    assert [item.member for item in bundle.members] == [first]
    assert bundle.members[0].truncated is False
    assert bundle.text_bytes == exact_first
    assert bundle.complete_for_scope is False
    assert bundle.omitted_members == (second, third)


def test_build_inputs_rejects_missing_member_and_bad_budget() -> None:
    """引用不在快照、已校验原文不可重建或预算非法时明确失败。"""
    with pytest.raises(ValueError, match="不在快照"):
        build_advisor_inputs(_snapshot(), ("skills/missing/SKILL.md",), max_text_bytes=100)
    for budget in (0, -1, True):
        with pytest.raises(ValueError, match="正整数"):
            build_advisor_inputs(_snapshot(), (MEMBER,), max_text_bytes=budget)
    broken = SnapshotEntry(MEMBER, hashlib.sha256(b"x").hexdigest(), b"x")
    with pytest.raises(ValueError, match="无法"):
        build_advisor_inputs(_snapshot(broken), (MEMBER,), max_text_bytes=100)


def test_parse_reply_locates_member_and_whitespace_normalized_excerpt() -> None:
    """合法纯 JSON 输出转为 model Finding，白字符差异仍可引用原文。"""
    reply = parse_advisor_reply(
        _encoded(_reply()), inspection_id=INSPECTION, members=_members(), max_findings=20
    )
    assert "补充异常订单" in reply.summary
    assert len(reply.findings) == 1
    finding = reply.findings[0]
    assert finding.source == "model"
    assert finding.severity == "medium"
    assert finding.code == "AMBIGUOUS_INSTRUCTION"
    assert finding.member == MEMBER
    assert finding.excerpt == "核对 订单。"
    assert finding.verbatim is True
    assert finding.suggestion == "补充异常订单的处理步骤。"
    assert len(finding.id) == 16
    assert finding.to_dict()["verbatim"] is True


def test_reply_without_exact_excerpt_is_downgraded_not_rejected() -> None:
    """无法在提交文本定位的摘录降级 verbatim=false，严重度保持模型判断。"""
    reply = _reply()
    reply["findings"][0]["excerpt"] = "材料中不存在的引文"
    reply["findings"][0]["severity"] = "high"
    parsed = parse_advisor_reply(
        _encoded(reply), inspection_id=INSPECTION, members=_members(), max_findings=20
    )
    finding = parsed.findings[0]
    assert finding.verbatim is False
    assert finding.excerpt == "材料中不存在的引文"
    assert finding.severity == "high"


def test_reply_empty_excerpt_not_verbatim_and_secret_output_redacted() -> None:
    """模型返回内容再次脱敏，空摘录不算引文。"""
    reply = _reply()
    reply["summary"] = "提到 sk-outputsecret123 和建议"
    reply["findings"][0]["excerpt"] = ""
    reply["findings"][0]["explanation"] = "使用 Bearer verysecret.token 不应回传"
    parsed = parse_advisor_reply(
        _encoded(reply), inspection_id=INSPECTION, members=_members(), max_findings=20
    )
    assert "sk-outputsecret123" not in parsed.summary
    assert parsed.findings[0].excerpt is None
    assert parsed.findings[0].verbatim is False
    assert "verysecret.token" not in parsed.findings[0].explanation


def test_reply_ids_are_index_stable_and_not_deterministic() -> None:
    """模型发现 ID 按本次输入序号派生，每次解析稳定。"""
    reply = _reply()
    reply["findings"].append(copy.deepcopy(reply["findings"][0]))
    raw = _encoded(reply)
    first = parse_advisor_reply(raw, inspection_id=INSPECTION, members=_members(), max_findings=20)
    second = parse_advisor_reply(raw, inspection_id=INSPECTION, members=_members(), max_findings=20)
    assert len({item.id for item in first.findings}) == 2
    assert [item.id for item in first.findings] == [item.id for item in second.findings]


@pytest.mark.parametrize(
    "mutate",
    [
        lambda r: r.update({"extra": True}),
        lambda r: r.pop("summary"),
        lambda r: r.update({"summary": 42}),
        lambda r: r.update({"summary": "x" * 2001}),
        lambda r: r.update({"findings": {}}),
        lambda r: r["findings"][0].update({"member": "skills/other/SKILL.md"}),
        lambda r: r["findings"][0].update({"extra": "x"}),
        lambda r: r["findings"][0].pop("section"),
        lambda r: r["findings"][0].update({"code": "STYLE_PREFERENCE"}),
        lambda r: r["findings"][0].update({"severity": "error"}),
        lambda r: r["findings"][0].update({"section": "x" * 201}),
        lambda r: r["findings"][0].update({"excerpt": "x" * 301}),
        lambda r: r["findings"][0].update({"explanation": "x" * 1001}),
        lambda r: r["findings"][0].update({"suggestion": "x" * 1001}),
        lambda r: r["findings"][0].update({"member": ["skills/demo/SKILL.md"]}),
        lambda r: r.update({"findings": [copy.deepcopy(r["findings"][0]) for _ in range(21)]}),
    ],
)
def test_reply_schema_violations_fail_bad_model_output(mutate) -> None:
    """额外字段、错类型、超长、越界枚举、未知成员与超数量全部拒绝。"""
    reply = _reply()
    mutate(reply)
    with pytest.raises(AdvisorProtocolError) as captured:
        parse_advisor_reply(
            _encoded(reply), inspection_id=INSPECTION, members=_members(), max_findings=20
        )
    assert captured.value.code == "BAD_MODEL_OUTPUT"


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "   ",
        "```json\n" + _encoded(_reply()) + "\n```",
        "not json",
        '{"summary":"x","summary":"y","findings":[]}',
        '{"summary":"x","findings":NaN}',
        "[]",
        "null",
        42,
        None,
    ],
)
def test_reply_non_strict_json_rejected(raw: object) -> None:
    """Markdown 包裹、重复键、非有限数、非字符串或非对象全部无效。"""
    with pytest.raises(AdvisorProtocolError):
        parse_advisor_reply(raw, inspection_id=INSPECTION, members=_members(), max_findings=20)
