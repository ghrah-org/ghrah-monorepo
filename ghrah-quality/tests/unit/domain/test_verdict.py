"""三态结论归约真值表与不可变报告测试。"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime

import pytest
from ghrah_quality.domain.models import Finding, SnapshotView, SubjectRef, sha256_digest
from ghrah_quality.domain.policies import (
    POLICIES,
    REVIEWED_TEXT_V1,
    STRUCTURE_V1,
    Policy,
    get_policy,
)
from ghrah_quality.domain.report import (
    AdvisorOutcome,
    build_report,
    initial_advisor,
    report_content_digest,
)
from ghrah_quality.domain.rules import DeterministicOutcome, evaluate_deterministic
from ghrah_quality.domain.verdict import reduce_verdict

NOW = datetime(2026, 12, 22, 10, 30, 0, tzinfo=UTC)
SUBJECT = SubjectRef("ability_candidate", "cand_demo", sha256_digest({"candidate": "demo"}))
INSPECTION_ID = "01900000-0000-7000-8000-000000000010"
REPORT_ID = "01900000-0000-7000-8000-000000000011"


def model_finding(index: int, severity: str = "medium") -> Finding:
    return Finding(
        id=f"model-{index}",
        source="model",
        code="AMBIGUOUS_INSTRUCTION",
        severity=severity,
        member="skills/demo/SKILL.md",
        explanation="步骤停止条件可以更明确。",
        excerpt="步骤",
        suggestion="补充停止条件。",
        verbatim=True,
    )


def deterministic(
    errors: int = 0, warnings: int = 0, *, complete: bool = True, limit: bool = False
):
    errs = tuple(
        Finding(
            f"err-{index}",
            "deterministic",
            "K003",
            "error",
            "skills/demo/SKILL.md",
            "名称不合法。",
        )
        for index in range(errors)
    )
    warns = tuple(
        Finding(
            f"warn-{index}",
            "deterministic",
            "K006",
            "warn",
            "skills/demo/SKILL.md",
            "描述过短。",
        )
        for index in range(warnings)
    )
    return DeterministicOutcome(
        members=({"member": "skills/demo/SKILL.md", "name": "demo", "status": "checked"},),
        errors=errs,
        warnings=warns,
        evaluated_members=("skills/demo/SKILL.md",) if complete or limit else (),
        not_evaluated_members=({},) if not complete and not limit else (),
        outside_scope_member_count=1 if limit else 0,
        complete_for_scope=complete,
        member_limit_exceeded=limit,
    )


def verdict(**overrides: object) -> tuple[str, tuple[str, ...]]:
    values: dict[str, object] = {
        "has_errors": False,
        "coverage_complete": True,
        "warning_count": 0,
        "warnings_block_pass": STRUCTURE_V1.warnings_block_pass,
        "advisor_required": STRUCTURE_V1.advisor_required,
        "advisor_status": "not_required",
        "advisor_error_code": None,
        "high_severity_present": False,
        "high_blocks_pass": STRUCTURE_V1.high_blocks_pass,
        "member_limit_exceeded": False,
        "text_budget_exceeded": False,
        "eligible_member_count": 1,
    }
    values.update(overrides)
    result = reduce_verdict(**values)  # type: ignore[arg-type]
    return result.verdict, result.reasons


def test_policy_catalog_is_stable_and_explicit() -> None:
    assert [policy.policy_id for policy in POLICIES] == ["structure.v1", "reviewed_text.v1"]
    assert get_policy("unknown") is None
    assert STRUCTURE_V1.policy_digest == STRUCTURE_V1.policy_digest
    assert STRUCTURE_V1.policy_digest != REVIEWED_TEXT_V1.policy_digest
    reviewed = REVIEWED_TEXT_V1.catalog_item()
    assert reviewed["advisor"]["mode"] == "required"
    assert reviewed["advisor"]["high_blocks_pass"] is True
    assert reviewed["limits"]["max_advisor_text_bytes"] == 49152
    assert STRUCTURE_V1.catalog_item()["advisor"] == {"mode": "disabled"}
    assert all(policy.rules_digest.startswith("sha256:") for policy in POLICIES)


@pytest.mark.parametrize(
    ("overrides", "expected"),
    [
        ({}, ("pass", ())),
        ({"has_errors": True}, ("reject", ("DETERMINISTIC_ERRORS",))),
        (
            {"has_errors": True, "advisor_required": True, "advisor_status": "failed"},
            ("reject", ("DETERMINISTIC_ERRORS",)),
        ),
        ({"warning_count": 2}, ("pass", ())),
        (
            {"warning_count": 2, "warnings_block_pass": True},
            ("reject", ("WARNINGS_BLOCKED",)),
        ),
        (
            {"warnings_block_pass": True},
            ("pass", ()),
        ),
        ({"coverage_complete": False}, ("inconclusive", ("INCOMPLETE_COVERAGE",))),
        (
            {"coverage_complete": False, "member_limit_exceeded": True},
            ("inconclusive", ("INCOMPLETE_COVERAGE", "MEMBER_LIMIT")),
        ),
        (
            {"coverage_complete": False, "eligible_member_count": 0},
            ("inconclusive", ("INCOMPLETE_COVERAGE", "NO_ELIGIBLE_MEMBERS")),
        ),
        (
            {"coverage_complete": False, "text_budget_exceeded": True},
            ("inconclusive", ("INCOMPLETE_COVERAGE", "TEXT_BUDGET_EXCEEDED")),
        ),
        (
            {"advisor_required": True, "advisor_status": "failed"},
            ("inconclusive", ("ADVISOR_FAILED",)),
        ),
        (
            {
                "advisor_required": True,
                "advisor_status": "failed",
                "advisor_error_code": "ADVISOR_TIMEOUT",
            },
            ("inconclusive", ("ADVISOR_TIMEOUT",)),
        ),
        (
            {
                "advisor_required": True,
                "advisor_status": "failed",
                "advisor_error_code": "BAD_MODEL_OUTPUT",
            },
            ("inconclusive", ("BAD_MODEL_OUTPUT",)),
        ),
        (
            {"advisor_required": True, "advisor_status": "cancelled"},
            ("inconclusive", ("ADVISOR_FAILED",)),
        ),
        (
            {
                "advisor_required": True,
                "advisor_status": "succeeded",
                "high_severity_present": True,
                "high_blocks_pass": True,
            },
            ("inconclusive", ("MODEL_HIGH_SEVERITY",)),
        ),
        (
            {
                "advisor_required": True,
                "advisor_status": "succeeded",
                "high_severity_present": True,
                "high_blocks_pass": False,
            },
            ("pass", ()),
        ),
        (
            {"advisor_required": True, "advisor_status": "succeeded"},
            ("pass", ()),
        ),
        (
            {
                "coverage_complete": False,
                "advisor_required": True,
                "advisor_status": "failed",
                "text_budget_exceeded": True,
            },
            (
                "inconclusive",
                ("INCOMPLETE_COVERAGE", "TEXT_BUDGET_EXCEEDED", "ADVISOR_FAILED"),
            ),
        ),
    ],
)
def test_reduce_verdict_truth_table(
    overrides: dict[str, object], expected: tuple[str, object]
) -> None:
    assert verdict(**overrides) == expected


def report_for(
    *,
    policy: Policy = STRUCTURE_V1,
    outcome: DeterministicOutcome | None = None,
    advisor: AdvisorOutcome | None = None,
    text_budget_exceeded: bool = False,
) -> dict[str, object]:
    outcome = outcome or deterministic()
    if advisor is None:
        advisor = (
            AdvisorOutcome(status="not_required")
            if not policy.advisor_required
            else AdvisorOutcome(status="succeeded")
        )
    return build_report(
        inspection_id=INSPECTION_ID,
        report_id=REPORT_ID,
        subject=SUBJECT,
        policy=policy,
        deterministic=outcome,
        advisor=advisor,
        created_at=NOW,
        text_budget_exceeded=text_budget_exceeded,
    )


def test_structure_pass_report_shape_digest_and_ttl() -> None:
    report = report_for()
    assert report["schema"] == "ghrah.quality-report/v1"
    assert report["verdict"] == "pass" and report["reasons"] == []
    assert report["subject"] == SUBJECT.to_dict()
    assert report["created_at"] == "2026-12-22T10:30:00Z"
    assert report["expires_at"] == "2026-12-23T10:30:00Z"
    assert report["advisor"] == {
        "required": False,
        "status": "not_required",
        "model_call_id": None,
        "error_code": None,
        "model": None,
        "usage": None,
        "summary": None,
        "findings": [],
    }
    assert report["coverage"]["complete_for_scope"] is True  # type: ignore[index]
    assert report["report_digest"] == report_content_digest(report)
    assert str(report["report_digest"]).startswith("sha256:")


def test_report_digest_ignores_only_stored_digest() -> None:
    report = report_for()
    altered = {**report, "verdict": "reject"}
    assert report_content_digest(altered) != report["report_digest"]


def test_warning_only_structure_report_is_pass_and_keeps_warning() -> None:
    report = report_for(outcome=deterministic(warnings=2))
    assert report["verdict"] == "pass"
    assert len(report["deterministic"]["warnings"]) == 2  # type: ignore[index]


def test_blocking_policy_rejects_warning_without_claiming_defect() -> None:
    policy = replace(STRUCTURE_V1, warnings_block_pass=True)
    report = report_for(policy=policy, outcome=deterministic(warnings=1))
    assert report["verdict"] == "reject"
    assert report["reasons"] == ["WARNINGS_BLOCKED"]
    assert report["deterministic"]["errors"] == []  # type: ignore[index]


def test_model_high_is_inconclusive_not_reject_and_keeps_finding() -> None:
    advisor = AdvisorOutcome(
        status="succeeded",
        model_call_id="inv-1",
        model="fixture-model",
        usage={"input_tokens": 10, "output_tokens": 5},
        summary="建议补充边界。",
        findings=(model_finding(0, "high"), model_finding(1, "low")),
    )
    report = report_for(policy=REVIEWED_TEXT_V1, advisor=advisor)
    assert report["verdict"] == "inconclusive"
    assert report["reasons"] == ["MODEL_HIGH_SEVERITY"]
    assert report["deterministic"]["errors"] == []  # type: ignore[index]
    assert len(report["advisor"]["findings"]) == 2  # type: ignore[index]
    assert all(item["source"] == "model" for item in report["advisor"]["findings"])  # type: ignore[index]


def test_model_medium_does_not_block_pass() -> None:
    advisor = AdvisorOutcome(status="succeeded", findings=(model_finding(0, "medium"),))
    report = report_for(policy=REVIEWED_TEXT_V1, advisor=advisor)
    assert report["verdict"] == "pass"
    assert report["reasons"] == []


@pytest.mark.parametrize(
    ("advisor", "reason"),
    [
        (AdvisorOutcome(status="failed", error_code="MODEL_UNAVAILABLE"), "ADVISOR_FAILED"),
        (AdvisorOutcome(status="failed", error_code="ADVISOR_TIMEOUT"), "ADVISOR_TIMEOUT"),
        (AdvisorOutcome(status="failed", error_code="BAD_MODEL_OUTPUT"), "BAD_MODEL_OUTPUT"),
        (AdvisorOutcome(status="cancelled"), "ADVISOR_FAILED"),
    ],
)
def test_reviewed_advisor_failures_never_pass(advisor: AdvisorOutcome, reason: str) -> None:
    report = report_for(policy=REVIEWED_TEXT_V1, advisor=advisor)
    assert report["verdict"] == "inconclusive"
    assert report["reasons"] == [reason]


def test_deterministic_reject_skips_advisor_and_still_rejects() -> None:
    outcome = deterministic(errors=1)
    assert initial_advisor(REVIEWED_TEXT_V1, outcome) == AdvisorOutcome(
        status="not_run_due_to_reject"
    )
    assert initial_advisor(STRUCTURE_V1, outcome) == AdvisorOutcome(status="not_required")
    report = report_for(
        policy=REVIEWED_TEXT_V1,
        outcome=outcome,
        advisor=AdvisorOutcome(status="not_run_due_to_reject"),
    )
    assert report["verdict"] == "reject"
    assert report["reasons"] == ["DETERMINISTIC_ERRORS"]
    assert report["advisor"]["status"] == "not_run_due_to_reject"  # type: ignore[index]


def test_text_budget_marks_coverage_incomplete_and_inconclusive() -> None:
    report = report_for(
        policy=REVIEWED_TEXT_V1,
        advisor=AdvisorOutcome(status="succeeded"),
        text_budget_exceeded=True,
    )
    assert report["verdict"] == "inconclusive"
    assert report["reasons"] == ["INCOMPLETE_COVERAGE", "TEXT_BUDGET_EXCEEDED"]
    assert report["coverage"]["complete_for_scope"] is False  # type: ignore[index]


def test_member_limit_report_is_inconclusive_with_reasons() -> None:
    report = report_for(outcome=deterministic(complete=False, limit=True))
    assert report["verdict"] == "inconclusive"
    assert report["reasons"] == ["INCOMPLETE_COVERAGE", "MEMBER_LIMIT"]


def test_no_eligible_members_report_is_inconclusive() -> None:
    empty = DeterministicOutcome((), (), (), (), (), 2, False, False)
    report = report_for(outcome=empty)
    assert report["verdict"] == "inconclusive"
    assert report["reasons"] == ["INCOMPLETE_COVERAGE", "NO_ELIGIBLE_MEMBERS"]
    assert report["coverage"]["complete_for_scope"] is False  # type: ignore[index]


def test_report_rejects_confirmed_mismatched_advisor_state() -> None:
    with pytest.raises(ValueError):
        report_for(
            policy=REVIEWED_TEXT_V1,
            advisor=AdvisorOutcome(status="not_required"),
        )
    with pytest.raises(ValueError):
        report_for(policy=REVIEWED_TEXT_V1, advisor=AdvisorOutcome(status="running"))
    with pytest.raises(ValueError):
        report_for(
            policy=REVIEWED_TEXT_V1,
            advisor=AdvisorOutcome(status="not_run_due_to_reject"),
        )


def test_valid_snapshot_through_report_gives_pass_without_model() -> None:
    from test_rules import entry, skill

    snapshot = SnapshotView(SUBJECT, SUBJECT.digest, (skill(), entry("README.md", "notes")))
    outcome = evaluate_deterministic(INSPECTION_ID, snapshot, STRUCTURE_V1)
    report = report_for(outcome=outcome)
    assert report["verdict"] == "pass"
    assert report["deterministic"]["members"][0]["status"] == "checked"  # type: ignore[index]
    assert report["coverage"]["outside_scope_member_count"] == 1  # type: ignore[index]
