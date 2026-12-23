"""确定性规则 K001–K008 与覆盖选择的行为测试。"""

from __future__ import annotations

import hashlib
import json

import pytest
from ghrah_quality.domain.models import SnapshotEntry, SnapshotView, SubjectRef, sha256_digest
from ghrah_quality.domain.policies import STRUCTURE_V1, Policy
from ghrah_quality.domain.rules import DeterministicOutcome, evaluate_deterministic

INSPECTION = "01900000-0000-7000-8000-000000000001"
SUBJECT = SubjectRef("ability_candidate", "cand_fixture", sha256_digest({"candidate": "fixture"}))
GOOD_DESCRIPTION = (
    "处理退款申请时核对订单与政策，给出清晰、可执行且有边界和停止条件的客服回复流程。"
)
GOOD_BODY = "# 流程\n\n1. 核对订单。\n2. 给出答复。\n"


def entry(path: str, data: bytes | str) -> SnapshotEntry:
    raw = data.encode("utf-8") if isinstance(data, str) else data
    return SnapshotEntry(path, hashlib.sha256(raw).hexdigest(), raw)


def skill(
    body: str = GOOD_BODY,
    *,
    name: str = "demo",
    description: str = GOOD_DESCRIPTION,
    directory: str = "demo",
    header: str | None = None,
) -> SnapshotEntry:
    if header is None:
        header = f"---\nname: {name}\ndescription: {description}\n---\n"
    return entry(f"skills/{directory}/SKILL.md", header + body)


def evaluate(*entries: SnapshotEntry, policy: Policy = STRUCTURE_V1) -> DeterministicOutcome:
    snapshot = SnapshotView(SUBJECT, SUBJECT.digest, tuple(entries))
    return evaluate_deterministic(INSPECTION, snapshot, policy)


def codes(outcome: DeterministicOutcome) -> list[str]:
    return [item.code for item in (*outcome.errors, *outcome.warnings)]


def only(outcome: DeterministicOutcome, code: str):
    matches = [item for item in (*outcome.errors, *outcome.warnings) if item.code == code]
    assert len(matches) == 1, codes(outcome)
    return matches[0]


def test_valid_skill_has_no_findings_and_is_checked() -> None:
    outcome = evaluate(
        entry("README.md", "package notes"), skill(), entry("scripts/run.sh", "echo")
    )
    assert codes(outcome) == []
    assert outcome.complete_for_scope is True
    assert outcome.evaluated_members == ("skills/demo/SKILL.md",)
    assert outcome.outside_scope_member_count == 2
    assert outcome.members[0]["name"] == "demo"
    assert outcome.members[0]["description_codepoints"] == len(GOOD_DESCRIPTION)
    assert outcome.members[0]["body_codepoints"] == len(GOOD_BODY)


@pytest.mark.parametrize("raw", [b"\xff\xfe", b"\x80abc", b"name: demo\x00\nbody"])
def test_k001_rejects_invalid_utf8_and_nul(raw: bytes) -> None:
    outcome = evaluate(entry("skills/demo/SKILL.md", raw))
    assert codes(outcome) == ["K001"]
    item = only(outcome, "K001")
    assert item.severity == "error"
    assert item.member == "skills/demo/SKILL.md"
    assert outcome.members[0]["name"] is None


@pytest.mark.parametrize(
    "header",
    [
        "---\nname: demo\n",
        "---\n- one\n- two\n---\n",
        "---\nname: [broken\n---\n",
        "---\nname: demo\nname: other\ndescription: x\n---\n",
        "---\n{}\n---\n",
        "---\n---\n",
    ],
)
def test_k002_rejects_unreadable_frontmatter(header: str) -> None:
    outcome = evaluate(entry("skills/demo/SKILL.md", header + GOOD_BODY))
    assert codes(outcome) == ["K002"]


def test_k002_duplicate_nested_key_is_rejected() -> None:
    header = (
        "---\nname: demo\n"
        "description: 这是一个足够长的合法描述，用来避免其他规则产生干扰结果。\n"
        "meta:\n  a: 1\n  a: 2\n---\n"
    )
    assert codes(evaluate(entry("skills/demo/SKILL.md", header + GOOD_BODY))) == ["K002"]


@pytest.mark.parametrize(
    "name",
    ["", "Demo", "demo_skill", "-demo", "demo-", "demo--skill", "演示", None, 12],
)
def test_k003_rejects_missing_or_malformed_name(name: object) -> None:
    header = f"---\nname: {name}\ndescription: {GOOD_DESCRIPTION}\n---\n"
    outcome = evaluate(entry("skills/demo/SKILL.md", header + GOOD_BODY))
    assert codes(outcome) == ["K003"]
    assert outcome.members[0]["name"] is None


def test_k003_name_must_equal_parent_directory() -> None:
    outcome = evaluate(skill(name="other"))
    item = only(outcome, "K003")
    assert "other" in item.explanation and "demo" in item.explanation
    assert outcome.members[0]["name"] is None


def test_missing_frontmatter_reports_missing_name_and_description_without_cascade() -> None:
    outcome = evaluate(entry("skills/demo/SKILL.md", "# 只有普通正文\n"))
    assert codes(outcome) == ["K003", "K004"]
    assert outcome.members[0]["name"] is None


def test_missing_frontmatter_blank_file_also_reports_empty_body() -> None:
    outcome = evaluate(entry("skills/demo/SKILL.md", " \n\t"))
    assert codes(outcome) == ["K003", "K004", "K005"]


@pytest.mark.parametrize("description", [None, "", "   \n\t", "x" * 1025, 42])
def test_k004_rejects_missing_blank_nonstring_or_oversized_description(description: object) -> None:
    header = f"---\nname: demo\ndescription: {json.dumps(description)}\n---\n"
    outcome = evaluate(entry("skills/demo/SKILL.md", header + GOOD_BODY))
    assert "K004" in codes(outcome)
    assert "K006" not in codes(outcome)


def test_k004_accepts_exactly_1024_trimmed_codepoints() -> None:
    description = "描" * 1024
    outcome = evaluate(skill(description=description))
    assert "K004" not in codes(outcome)


@pytest.mark.parametrize("body", ["", " \n\t\n", "---\n", "   \n# Only heading\n"])
def test_k005_rejects_blank_body(body: str) -> None:
    outcome = evaluate(skill(body=body))
    assert codes(outcome) == ["K005"]


def test_k006_counts_non_whitespace_characters_and_warns() -> None:
    short = "短 " * 19 + "描"
    outcome = evaluate(skill(description=short))
    assert codes(outcome) == ["K006"]
    assert only(outcome, "K006").severity == "warn"
    assert evaluate(skill(description="有" * 40)).warnings == ()


def test_k007_ignores_valid_links_external_anchors_and_code() -> None:
    body = (
        "# 正文\n"
        '[指南](guide.md) [带标题](<nested/guide.md> "标题")\n'
        "[锚点](guide.md#install) [查询](guide.md?raw=1) [同页](#top)\n"
        "[外部](https://example.com/missing) [邮件](mailto:a@example.com)\n"
        "[引用][r]\n\n"
        '[r]: assets/data.txt "资源"\n'
        "行内 `[假](missing-inline.md)` 不算。\n"
        "```markdown\n[围栏内](missing-fence.md)\n```\n"
        "~~~~\n[r2]: missing-tilde.md\n~~~~\n"
    )
    outcome = evaluate(
        skill(body=body),
        entry("skills/demo/guide.md", "# guide"),
        entry("skills/demo/nested/guide.md", "# nested"),
        entry("skills/demo/assets/data.txt", "data"),
    )
    assert codes(outcome) == []
    assert outcome.complete_for_scope is True


def test_k007_reports_outside_missing_targets_and_reference_definitions() -> None:
    body = (
        "# 正文\n"
        "[越界](../../outside.md)\n"
        "[兄弟](../other/README.md)\n"
        "[丢失](missing.md#part)\n"
        "`[代码忽略](missing-inline.md)`\n"
        "```markdown\n[围栏忽略](missing-fence.md)\n```\n"
        '   [ref]: docs/missing.txt "title"\n'
    )
    outcome = evaluate(skill(body=body), entry("skills/other/README.md", "other"))
    broken = [item for item in outcome.errors if item.code == "K007"]
    assert [(item.line, item.excerpt) for item in broken] == [
        (2, "../../outside.md"),
        (3, "../other/README.md"),
        (4, "missing.md#part"),
        (9, "docs/missing.txt"),
    ]
    assert "越出" in broken[0].explanation
    assert "索引" in broken[2].explanation
    assert len({item.id for item in broken}) == 4
    assert all(len(item.id) == 16 for item in broken)


def test_k007_reference_in_fence_or_inline_code_is_ignored() -> None:
    body = "# 正文\n```\n[r]: missing.md\n```\n`[r2](missing2.md)`\n"
    assert codes(evaluate(skill(body=body))) == []


def test_k008_warns_only_after_12000_body_codepoints() -> None:
    prefix = "# 正文\n"
    exact = evaluate(skill(body=prefix + "文" * (12000 - len(prefix))))
    assert codes(exact) == []
    over = evaluate(skill(body=prefix + "文" * (12001 - len(prefix))))
    assert codes(over) == ["K008"]
    assert only(over, "K008").severity == "warn"


def test_warning_and_error_can_coexist_without_short_circuit() -> None:
    body = "# 短\n[缺失](none.md)\n"
    outcome = evaluate(skill(description="太短", body=body))
    assert codes(outcome) == ["K007", "K006"]


def test_member_limit_checks_only_first_16_paths_in_utf8_order() -> None:
    skipped = [entry(f"skills/{index:02d}/SKILL.md", b"\xff") for index in range(17)]
    outcome = evaluate(entry("README.md", "x"), *reversed(skipped))
    assert len(outcome.evaluated_members) == 16
    assert outcome.evaluated_members[-1] == "skills/15/SKILL.md"
    assert outcome.members[-1]["member"] == "skills/15/SKILL.md"
    assert outcome.member_limit_exceeded is True
    assert outcome.complete_for_scope is False
    assert outcome.outside_scope_member_count == 2
    assert len(outcome.errors) == 16


def test_oversized_member_is_not_evaluated_and_breaks_completeness() -> None:
    huge = skill(body="# 正文\n" + "a" * 65536)
    outcome = evaluate(huge)
    assert outcome.errors == () and outcome.warnings == ()
    assert outcome.members == ()
    assert outcome.not_evaluated_members == (
        {"member": "skills/demo/SKILL.md", "reason": "MEMBER_TOO_LARGE"},
    )
    assert outcome.complete_for_scope is False


def test_no_skill_members_is_incomplete_not_pass() -> None:
    outcome = evaluate(entry("scripts/run.sh", "echo hi"), entry("README.md", "docs"))
    assert outcome.evaluated_members == ()
    assert outcome.complete_for_scope is False
    assert outcome.outside_scope_member_count == 2


def test_member_bytes_exactly_at_limit_is_evaluated() -> None:
    base = skill()
    padding = 65536 - len(base.data)
    entry_at_limit = entry("skills/demo/SKILL.md", base.data + b"\n" + b"a" * (padding - 1))
    assert len(entry_at_limit.data) == 65536
    outcome = evaluate(entry_at_limit)
    assert outcome.evaluated_members == ("skills/demo/SKILL.md",)
    assert outcome.not_evaluated_members == ()
