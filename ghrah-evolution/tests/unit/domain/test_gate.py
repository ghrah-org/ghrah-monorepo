"""质量门只依据可校验的报告和事实，不把通过误当作行为验证或发布许可。"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from ghrah_evolution.domain.gate import GATE_SCHEMA, evaluate_gate
from ghrah_evolution.domain.models import sha256_digest
from ghrah_evolution.domain.policies import TRUSTED_QUALITY_POLICIES, TRUSTED_QUALITY_RULES

NOW = datetime(2026, 12, 22, 12, 0, tzinfo=UTC)
MEMBER = "skills/demo/SKILL.md"
CANDIDATE_DIGEST = "sha256:" + "a" * 64
REPORT_DIGEST = "sha256:" + "b" * 64
ASSESSMENT_ID = "assessment-1"


def make_candidate(**overrides: object) -> dict:
    candidate = {
        "id": "candidate-1",
        "target_member": MEMBER,
        "changed_paths": [MEMBER],
        "patch_valid": True,
        "patch_error": None,
        "core_candidate_id": "core-candidate-1",
        "core_candidate_digest": CANDIDATE_DIGEST,
        "baseline_version_id": "ver-1",
        "baseline_digest": "sha256:" + "c" * 64,
    }
    candidate.update(overrides)
    return candidate


def make_stage(**overrides: object) -> dict:
    stage = {
        "status": "staged",
        "candidate_id": "core-candidate-1",
        "digest": CANDIDATE_DIGEST,
        "baseline_version_id": "ver-1",
        "baseline_digest": "sha256:" + "c" * 64,
        "changed_paths": [MEMBER],
    }
    stage.update(overrides)
    return stage


def make_report(**overrides: object) -> dict:
    policy_id, version, policy_digest = next(
        (key[0], key[1], digest)
        for key, digest in TRUSTED_QUALITY_POLICIES.items()
        if key[0] == "reviewed_text.v1"
    )
    payload: dict = {
        "schema": "ghrah.quality-report/v1",
        "report_id": "report-1",
        "inspection_id": "inspection-1",
        "subject": {
            "kind": "ability_candidate",
            "id": "core-candidate-1",
            "digest": CANDIDATE_DIGEST,
        },
        "policy": {
            "id": policy_id,
            "version": version,
            "policy_digest": policy_digest,
            "rules_digest": TRUSTED_QUALITY_RULES[policy_id],
        },
        "verdict": "pass",
        "coverage": {
            "declared_scope": "skill_text",
            "complete_for_scope": True,
            "evaluated_members": [MEMBER],
        },
        "created_at": "2026-12-22T11:50:00Z",
        "expires_at": "2026-12-23T11:50:00Z",
    }
    payload.update(overrides)
    return {**payload, "report_digest": sha256_digest(payload)}


def evaluate(**overrides: object) -> dict:
    kwargs: dict = {
        "candidate": make_candidate(),
        "core_stage": make_stage(),
        "latest_assessment": {"id": ASSESSMENT_ID, "status": "completed", "report": make_report()},
        "review": None,
        "now": NOW,
        "evaluation_id": "eval-1",
    }
    kwargs.update(overrides)
    return evaluate_gate(**kwargs)


def check(result: dict, code: str) -> dict:
    return next(item for item in result["checks"] if item["code"] == code)


def test_eligible_facts_still_forbid_auto_publication_and_mark_behavior_not_run() -> None:
    result = evaluate()
    assert result["schema"] == GATE_SCHEMA
    assert result["eligible"] is True
    assert result["behavior"] == "not_run"
    assert result["human_approval_required"] is True
    assert result["automatic_publication_allowed"] is False
    assert result["reasons"] == []
    assert check(result, "quality_pass") == {"code": "quality_pass", "status": "pass"}
    assert check(result, "behavior") == {"code": "behavior", "status": "not_run"}
    assert check(result, "human_approval")["reason_code"] == "REVIEW_REQUIRED"


def test_human_approval_is_bound_to_stable_digest_and_not_fact_changes() -> None:
    result = evaluate()
    approval = {
        "decision": "approved",
        "gate_digest": result["evaluation_digest"],
        "report_digest": result["report_digest"],
        "assessment_id": ASSESSMENT_ID,
    }
    approved = evaluate(review=approval)
    assert check(approved, "human_approval") == {"code": "human_approval", "status": "pass"}
    assert approved["evaluation_digest"] == result["evaluation_digest"]
    stale = evaluate(review={**approval, "gate_digest": "sha256:" + "0" * 64})
    assert check(stale, "human_approval")["reason_code"] == "APPROVAL_STALE"
    rejected = evaluate(review={**approval, "decision": "rejected"})
    assert check(rejected, "human_approval")["reason_code"] == "REVIEW_REJECTED"
    changed = evaluate(
        review=approval,
        candidate=make_candidate(patch_valid=False),
    )
    assert changed["eligible"] is False
    assert changed["evaluation_digest"] != result["evaluation_digest"]


def test_grade_requires_trusted_policy_exact_digest_subject_and_coverage() -> None:
    bad_digest = make_report()
    bad_digest["report_digest"] = "sha256:" + "0" * 64
    cases = [
        (
            make_report(
                subject={"kind": "ability_candidate", "id": "other", "digest": CANDIDATE_DIGEST}
            ),
            "QUALITY_BINDING_MISMATCH",
        ),
        (
            make_report(
                policy={"id": "freeform", "version": 1, "policy_digest": "x", "rules_digest": "y"}
            ),
            "QUALITY_POLICY_NOT_ALLOWED",
        ),
        (bad_digest, "QUALITY_BINDING_MISMATCH"),
        (make_report(verdict="reject"), "QUALITY_REJECTED"),
        (make_report(verdict="inconclusive"), "QUALITY_INCONCLUSIVE"),
        (
            make_report(
                coverage={
                    "declared_scope": "skill_text",
                    "complete_for_scope": False,
                    "evaluated_members": [MEMBER],
                }
            ),
            "COVERAGE_INCOMPLETE",
        ),
        (
            make_report(
                coverage={
                    "declared_scope": "skill_text",
                    "complete_for_scope": True,
                    "evaluated_members": [],
                }
            ),
            "QUALITY_NOT_PASS",
        ),
    ]
    for report, expected in cases:
        result = evaluate(
            latest_assessment={"id": ASSESSMENT_ID, "status": "completed", "report": report}
        )
        assert result["eligible"] is False
        assert check(result, "quality_pass")["reason_code"] == expected


def test_pending_failed_cancelled_reports_never_qualify() -> None:
    for status, expected in [
        ("submitting", "QUALITY_PENDING"),
        ("pending", "QUALITY_PENDING"),
        ("failed", "QUALITY_UNAVAILABLE"),
        ("cancelled", "QUALITY_UNAVAILABLE"),
    ]:
        result = evaluate(latest_assessment={"id": ASSESSMENT_ID, "status": status})
        assert check(result, "quality_pass")["reason_code"] == expected
        assert result["eligible"] is False
    missing = evaluate(latest_assessment=None)
    assert check(missing, "quality_pass")["reason_code"] == "QUALITY_PENDING"
    assert check(missing, "report_fresh")["reason_code"] == "QUALITY_REPORT_EXPIRED"


def test_freshness_rejects_expired_and_future_reports() -> None:
    expired = evaluate(now=datetime(2026, 12, 24, 0, 0, tzinfo=UTC))
    assert check(expired, "report_fresh")["reason_code"] == "QUALITY_REPORT_EXPIRED"
    result = evaluate(
        latest_assessment={
            "id": ASSESSMENT_ID,
            "status": "completed",
            "report": make_report(expires_at="2026-12-22T12:00:00Z"),
        }
    )
    assert check(result, "report_fresh")["reason_code"] == "QUALITY_REPORT_EXPIRED"
    future = make_report(created_at="2026-12-22T12:01:00Z", expires_at="2026-12-23T12:00:00Z")
    invalid = evaluate(
        latest_assessment={"id": ASSESSMENT_ID, "status": "completed", "report": future}
    )
    assert check(invalid, "report_fresh")["reason_code"] == "REPORT_TIME_INVALID"
    just_before = evaluate(now=NOW + timedelta(seconds=29))
    assert check(just_before, "report_fresh")["status"] == "pass"


def test_patch_and_core_stage_mismatch_are_independent_failures() -> None:
    patch = evaluate(candidate=make_candidate(patch_error="OUT_OF_SCOPE_PATCH"))
    assert check(patch, "patch_local")["reason_code"] == "OUT_OF_SCOPE_PATCH"
    local = evaluate(candidate=make_candidate(changed_paths=["skills/demo/other.md"]))
    assert check(local, "patch_local")["reason_code"] == "INVALID_PATCH"
    stage = evaluate(core_stage=make_stage(digest="sha256:" + "d" * 64))
    assert check(stage, "core_staged")["reason_code"] == "CORE_DIGEST_MISMATCH"
    scope = evaluate(core_stage=make_stage(changed_paths=["x"]))
    assert check(scope, "core_staged")["reason_code"] == "CORE_SCOPE_MISMATCH"
    missing = evaluate(core_stage=None)
    assert check(missing, "core_staged")["reason_code"] == "NOT_STAGED"
    cancelled = evaluate(run_cancelled=True)
    assert check(cancelled, "core_staged")["reason_code"] == "RUN_CANCELLED"
    assert cancelled["eligible"] is False
