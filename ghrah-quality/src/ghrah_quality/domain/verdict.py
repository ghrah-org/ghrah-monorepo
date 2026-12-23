"""确定性三态结论归约；不读时钟、数据库或模型文本。"""

from __future__ import annotations

from dataclasses import dataclass

REASON_ORDER = (
    "DETERMINISTIC_ERRORS",
    "WARNINGS_BLOCKED",
    "INCOMPLETE_COVERAGE",
    "MEMBER_LIMIT",
    "TEXT_BUDGET_EXCEEDED",
    "ADVISOR_FAILED",
    "ADVISOR_TIMEOUT",
    "BAD_MODEL_OUTPUT",
    "MODEL_HIGH_SEVERITY",
    "NO_ELIGIBLE_MEMBERS",
)


@dataclass(frozen=True, slots=True)
class VerdictDecision:
    """结论及生成它的稳定原因码和模板说明。"""

    verdict: str
    reasons: tuple[str, ...]
    summary: str


def _advisor_failure_reason(status: str, error_code: str | None) -> str:
    if status == "cancelled":
        return "ADVISOR_FAILED"
    if error_code == "ADVISOR_TIMEOUT":
        return "ADVISOR_TIMEOUT"
    if error_code == "BAD_MODEL_OUTPUT":
        return "BAD_MODEL_OUTPUT"
    return "ADVISOR_FAILED"


def reduce_verdict(
    *,
    has_errors: bool,
    coverage_complete: bool,
    warning_count: int,
    warnings_block_pass: bool,
    advisor_required: bool,
    advisor_status: str,
    advisor_error_code: str | None,
    high_severity_present: bool,
    high_blocks_pass: bool,
    member_limit_exceeded: bool,
    text_budget_exceeded: bool,
    eligible_member_count: int,
) -> VerdictDecision:
    """按唯一真值表归约结论；模型仅能以 high 严重度参与阻断判断。"""
    if has_errors:
        return VerdictDecision(
            "reject",
            ("DETERMINISTIC_ERRORS",),
            "确定性检查发现阻断错误，报告结论为拒绝。",
        )

    reasons: set[str] = set()
    if not coverage_complete:
        reasons.add("INCOMPLETE_COVERAGE")
    if member_limit_exceeded:
        reasons.add("MEMBER_LIMIT")
    if text_budget_exceeded:
        reasons.add("TEXT_BUDGET_EXCEEDED")
    if eligible_member_count == 0:
        reasons.add("NO_ELIGIBLE_MEMBERS")

    advisor_incomplete = advisor_required and advisor_status != "succeeded"
    if advisor_incomplete:
        reasons.add(_advisor_failure_reason(advisor_status, advisor_error_code))
    model_blocks = (
        advisor_required
        and advisor_status == "succeeded"
        and high_severity_present
        and high_blocks_pass
    )
    if model_blocks:
        reasons.add("MODEL_HIGH_SEVERITY")

    if reasons:
        ordered = tuple(reason for reason in REASON_ORDER if reason in reasons)
        return VerdictDecision("inconclusive", ordered, _inconclusive_summary(ordered))

    if warnings_block_pass and warning_count > 0:
        return VerdictDecision(
            "reject",
            ("WARNINGS_BLOCKED",),
            "策略将警告视为阻断项，报告结论为拒绝。",
        )

    return VerdictDecision(
        "pass",
        (),
        "在报告列出的范围内未发现阻断项；这不代表整个 Ability 包通过或可发布。",
    )


def _inconclusive_summary(reasons: tuple[str, ...]) -> str:
    if "NO_ELIGIBLE_MEMBERS" in reasons:
        return "声明范围内没有可检查的 Skill 文本，报告结论为无法判定。"
    if "MODEL_HIGH_SEVERITY" in reasons:
        return "文本顾问提出高严重度意见，需要人工判断，不能据此通过。"
    if "BAD_MODEL_OUTPUT" in reasons:
        return "文本顾问返回的内容不符合约束，不能据此通过。"
    if "ADVISOR_TIMEOUT" in reasons:
        return "文本顾问未在时限内完成，不能据此通过。"
    if "ADVISOR_FAILED" in reasons:
        return "文本顾问未成功完成，不能据此通过。"
    if "TEXT_BUDGET_EXCEEDED" in reasons:
        return "待审文本超出策略预算，未覆盖的部分不能据此通过。"
    if "MEMBER_LIMIT" in reasons:
        return "Skill 成员数量超出策略上限，未检查的成员不能据此通过。"
    return "声明范围未被完整检查，未覆盖的部分不能据此通过。"
