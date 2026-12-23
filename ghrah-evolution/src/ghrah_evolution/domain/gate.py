"""自进化的质量门：只读已校验的类型化事实，不读模型自由文本。"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import Any

from .models import parse_timestamp, sha256_digest, utc_timestamp
from .policies import TRUSTED_QUALITY_POLICIES, TRUSTED_QUALITY_RULES

GATE_SCHEMA = "ghrah.evolution-gate/v1"
_CLOCK_TOLERANCE = timedelta(seconds=30)


def _check(code: str, passed: bool, reason: str | None = None, detail: str | None = None) -> dict:
    item: dict[str, str] = {"code": code, "status": "pass" if passed else "fail"}
    if not passed and reason is not None:
        item["reason_code"] = reason
    if detail is not None:
        item["detail"] = detail
    return item


def _patch_check(candidate: dict[str, Any]) -> dict[str, str]:
    error = candidate.get("patch_error")
    if error == "OUT_OF_SCOPE_PATCH":
        return _check("patch_local", False, "OUT_OF_SCOPE_PATCH")
    valid = candidate.get("patch_valid") is True
    scope_ok = candidate.get("changed_paths") == [candidate.get("target_member")]
    return _check(
        "patch_local", valid and scope_ok, None if valid and scope_ok else "INVALID_PATCH"
    )


def _core_check(
    candidate: dict[str, Any], core_stage: dict[str, Any] | None, cancelled: bool
) -> dict[str, str]:
    if cancelled:
        return _check("core_staged", False, "RUN_CANCELLED")
    if not isinstance(core_stage, dict) or core_stage.get("status") != "staged":
        return _check("core_staged", False, "NOT_STAGED")
    if (
        core_stage.get("candidate_id") != candidate.get("core_candidate_id")
        or core_stage.get("digest") != candidate.get("core_candidate_digest")
        or core_stage.get("baseline_version_id") != candidate.get("baseline_version_id")
        or core_stage.get("baseline_digest") != candidate.get("baseline_digest")
    ):
        return _check("core_staged", False, "CORE_DIGEST_MISMATCH")
    changed = core_stage.get("changed_paths")
    if (
        not isinstance(changed, list)
        or len(changed) != 1
        or changed[0] != candidate.get("target_member")
    ):
        return _check("core_staged", False, "CORE_SCOPE_MISMATCH")
    return _check("core_staged", True)


def _assessment_report(assessment: dict[str, Any]) -> dict[str, Any] | None:
    report = assessment.get("report")
    if report is None and isinstance(assessment.get("report_json"), str):
        try:
            report = json.loads(assessment["report_json"])
        except json.JSONDecodeError:
            return None
    return report if isinstance(report, dict) else None


def _quality_check(
    candidate: dict[str, Any], assessment: dict[str, Any] | None
) -> tuple[dict[str, str], dict[str, Any] | None, str | None]:
    if not isinstance(assessment, dict):
        return _check("quality_pass", False, "QUALITY_PENDING"), None, None
    status = assessment.get("status")
    if status in ("submitting", "pending"):
        return _check("quality_pass", False, "QUALITY_PENDING"), None, None
    if status in ("failed", "cancelled"):
        return _check("quality_pass", False, "QUALITY_UNAVAILABLE"), None, None
    report = _assessment_report(assessment)
    if report is None:
        return _check("quality_pass", False, "QUALITY_UNAVAILABLE"), None, None
    report_digest = report.get("report_digest")
    content = {key: value for key, value in report.items() if key != "report_digest"}
    if not isinstance(report_digest, str) or sha256_digest(content) != report_digest:
        return _check("quality_pass", False, "QUALITY_BINDING_MISMATCH"), None, None
    subject = report.get("subject")
    expected = {
        "kind": "ability_candidate",
        "id": candidate.get("core_candidate_id"),
        "digest": candidate.get("core_candidate_digest"),
    }
    if subject != expected:
        return _check("quality_pass", False, "QUALITY_BINDING_MISMATCH"), report, report_digest
    policy = report.get("policy")
    if not isinstance(policy, dict):
        return _check("quality_pass", False, "QUALITY_POLICY_NOT_ALLOWED"), report, report_digest
    identifier = policy.get("id")
    version = policy.get("version")
    trusted = TRUSTED_QUALITY_POLICIES.get((identifier, version))
    if (
        trusted is None
        or policy.get("policy_digest") != trusted
        or policy.get("rules_digest") != TRUSTED_QUALITY_RULES.get(identifier)
    ):
        return _check("quality_pass", False, "QUALITY_POLICY_NOT_ALLOWED"), report, report_digest
    verdict = report.get("verdict")
    if verdict == "reject":
        return _check("quality_pass", False, "QUALITY_REJECTED"), report, report_digest
    if verdict == "inconclusive":
        return _check("quality_pass", False, "QUALITY_INCONCLUSIVE"), report, report_digest
    if verdict != "pass":
        return _check("quality_pass", False, "QUALITY_NOT_PASS"), report, report_digest
    coverage = report.get("coverage")
    if (
        not isinstance(coverage, dict)
        or coverage.get("declared_scope") != "skill_text"
        or coverage.get("complete_for_scope") is not True
    ):
        return _check("quality_pass", False, "COVERAGE_INCOMPLETE"), report, report_digest
    evaluated = coverage.get("evaluated_members")
    if not isinstance(evaluated, list) or candidate.get("target_member") not in evaluated:
        return _check("quality_pass", False, "QUALITY_NOT_PASS"), report, report_digest
    return _check("quality_pass", True), report, report_digest


def _freshness_check(report: dict[str, Any] | None, now: datetime) -> dict[str, str]:
    if report is None:
        return _check("report_fresh", False, "QUALITY_REPORT_EXPIRED")
    try:
        expires = parse_timestamp(report["expires_at"])
        created = parse_timestamp(report["created_at"])
    except KeyError, TypeError, ValueError:
        return _check("report_fresh", False, "REPORT_TIME_INVALID")
    if created > now + _CLOCK_TOLERANCE:
        return _check("report_fresh", False, "REPORT_TIME_INVALID")
    if now >= expires:
        return _check("report_fresh", False, "QUALITY_REPORT_EXPIRED")
    return _check("report_fresh", True)


def _human_check(
    review: dict[str, Any] | None,
    digest: str,
    report_digest: str | None,
    assessment_id: str | None,
) -> dict[str, str]:
    if not isinstance(review, dict):
        return _check("human_approval", False, "REVIEW_REQUIRED")
    if review.get("decision") == "rejected":
        return _check("human_approval", False, "REVIEW_REJECTED")
    if (
        review.get("decision") != "approved"
        or review.get("gate_digest") != digest
        or review.get("report_digest") not in (None, report_digest)
        or review.get("assessment_id") not in (None, assessment_id)
    ):
        return _check("human_approval", False, "APPROVAL_STALE")
    return _check("human_approval", True)


def evaluate_gate(
    *,
    candidate: dict[str, Any],
    core_stage: dict[str, Any] | None,
    latest_assessment: dict[str, Any] | None,
    review: dict[str, Any] | None,
    now: datetime,
    evaluation_id: str,
    run_cancelled: bool = False,
) -> dict[str, Any]:
    """按当前事实计算门禁并返回带稳定摘要的完整评估。"""
    if now.tzinfo is None:
        raise ValueError("门禁时间必须带时区")
    now = now.astimezone(UTC)
    patch = _patch_check(candidate)
    core = _core_check(candidate, core_stage, run_cancelled)
    quality, report, report_digest = _quality_check(candidate, latest_assessment)
    fresh = _freshness_check(report, now)
    behavior = {"code": "behavior", "status": "not_run"}
    facts = [patch, core, quality, fresh]
    eligible = all(item["status"] == "pass" for item in facts)
    reasons = [item["reason_code"] for item in facts if "reason_code" in item]
    stable = {
        "schema": GATE_SCHEMA,
        "candidate_id": candidate.get("id"),
        "assessment_id": latest_assessment.get("id")
        if isinstance(latest_assessment, dict)
        else None,
        "report_digest": report_digest,
        "checks": facts,
        "eligible": eligible,
        "reasons": reasons,
        "behavior": "not_run",
        "human_approval_required": True,
        "automatic_publication_allowed": False,
    }
    digest = sha256_digest(stable)
    human = _human_check(
        review,
        digest,
        report_digest,
        latest_assessment.get("id") if isinstance(latest_assessment, dict) else None,
    )
    return {
        **stable,
        "evaluation_id": evaluation_id,
        "evaluation_digest": digest,
        "checks": [*facts, behavior, human],
        "evaluated_at": utc_timestamp(now),
    }
