"""把确定性结果与可选的受约束顾问结果固定为不可变报告。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from .models import Finding, SubjectRef, sha256_digest
from .policies import Policy
from .rules import DeterministicOutcome
from .verdict import reduce_verdict

ADVISOR_STATUSES = (
    "not_required",
    "not_run_due_to_reject",
    "running",
    "succeeded",
    "failed",
    "cancelled",
)


@dataclass(frozen=True, slots=True)
class AdvisorOutcome:
    """顾问阶段交给报告领域的最终状态；running 仅可出现于检查视图。"""

    status: str
    model_call_id: str | None = None
    error_code: str | None = None
    model: str | None = None
    usage: dict[str, Any] | None = None
    summary: str | None = None
    findings: tuple[Finding, ...] = ()


def utc_timestamp(value: datetime) -> str:
    """把带时区时间格式化为 UTC RFC3339 秒精度。"""
    if value.tzinfo is None:
        raise ValueError("报告时间必须带时区")
    return value.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def initial_advisor(policy: Policy, deterministic: DeterministicOutcome) -> AdvisorOutcome:
    """按策略与确定性结果给出无需模型时的固定初始顾问状态。"""
    if not policy.advisor_required:
        return AdvisorOutcome(status="not_required")
    if deterministic.errors:
        return AdvisorOutcome(status="not_run_due_to_reject")
    return AdvisorOutcome(status="running")


def build_report(
    *,
    inspection_id: str,
    report_id: str,
    subject: SubjectRef,
    policy: Policy,
    deterministic: DeterministicOutcome,
    advisor: AdvisorOutcome,
    created_at: datetime,
    text_budget_exceeded: bool = False,
) -> dict[str, Any]:
    """生成规范报告并写入自校验摘要；不修改传入结果或任何外部状态。"""
    if advisor.status not in ADVISOR_STATUSES or advisor.status == "running":
        raise ValueError("报告只能包含已终止的顾问状态")
    if policy.advisor_required != (advisor.status != "not_required"):
        raise ValueError("顾问状态与策略要求不一致")
    if advisor.status == "not_run_due_to_reject" and not deterministic.errors:
        raise ValueError("只有确定性拒绝才能跳过顾问")

    coverage_complete = deterministic.complete_for_scope and not text_budget_exceeded
    high_present = advisor.status == "succeeded" and any(
        item.severity == "high" for item in advisor.findings
    )
    decision = reduce_verdict(
        has_errors=bool(deterministic.errors),
        coverage_complete=coverage_complete,
        warning_count=len(deterministic.warnings),
        warnings_block_pass=policy.warnings_block_pass,
        advisor_required=policy.advisor_required,
        advisor_status=advisor.status,
        advisor_error_code=advisor.error_code,
        high_severity_present=high_present,
        high_blocks_pass=policy.high_blocks_pass,
        member_limit_exceeded=deterministic.member_limit_exceeded,
        text_budget_exceeded=text_budget_exceeded,
        eligible_member_count=len(deterministic.evaluated_members),
    )
    created = utc_timestamp(created_at)
    expires = utc_timestamp(created_at + timedelta(seconds=policy.report_ttl_seconds))
    payload: dict[str, Any] = {
        "schema": "ghrah.quality-report/v1",
        "report_id": report_id,
        "inspection_id": inspection_id,
        "subject": subject.to_dict(),
        "policy": policy.reference(),
        "verdict": decision.verdict,
        "reasons": list(decision.reasons),
        "summary": decision.summary,
        "coverage": {
            "declared_scope": policy.scope,
            "complete_for_scope": coverage_complete,
            "evaluated_members": list(deterministic.evaluated_members),
            "not_evaluated_members": [dict(item) for item in deterministic.not_evaluated_members],
            "outside_scope_member_count": deterministic.outside_scope_member_count,
            "limits": {
                "max_skill_members": policy.limits["max_skill_members"],
                "max_member_bytes": policy.limits["max_member_bytes"],
            },
        },
        "deterministic": {
            "status": "completed",
            "errors": [item.to_dict() for item in deterministic.errors],
            "warnings": [item.to_dict() for item in deterministic.warnings],
            "members": [dict(item) for item in deterministic.members],
        },
        "advisor": {
            "required": policy.advisor_required,
            "status": advisor.status,
            "model_call_id": advisor.model_call_id,
            "error_code": advisor.error_code,
            "model": advisor.model,
            "usage": advisor.usage,
            "summary": advisor.summary,
            "findings": [item.to_dict() for item in advisor.findings],
        },
        "created_at": created,
        "expires_at": expires,
    }
    return {**payload, "report_digest": sha256_digest(payload)}


def report_content_digest(report: dict[str, Any]) -> str:
    """按去掉 report_digest 后的规范内容重算摘要，供读取时校验。"""
    return sha256_digest({key: value for key, value in report.items() if key != "report_digest"})
