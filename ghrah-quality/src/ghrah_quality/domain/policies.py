"""代码发布时固定的内置质检策略；不接受运行时自定义规则。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .models import sha256_digest

SCOPE_SKILL_TEXT = "skill_text"
RULES_IMPLEMENTATION = "ghrah-quality.rules/2026-12-22.v1"
RULES_DIGEST = sha256_digest(
    {
        "implementation": RULES_IMPLEMENTATION,
        "rule_ids": ["K001", "K002", "K003", "K004", "K005", "K006", "K007", "K008"],
        "traversal": "member-path-utf8",
        "markdown": "inline-links-and-reference-definitions/v1",
    }
)


@dataclass(frozen=True, slots=True)
class Policy:
    """内置策略的完整、可摘要参数。"""

    policy_id: str
    version: int
    scope: str
    limits: dict[str, int]
    warnings_block_pass: bool
    advisor: dict[str, Any]
    report_ttl_seconds: int

    @property
    def rules_digest(self) -> str:
        """返回当前规则实现的固定摘要。"""
        return RULES_DIGEST

    @property
    def advisor_required(self) -> bool:
        """指示该策略是否必须成功完成文本顾问。"""
        return self.advisor.get("mode") == "required"

    @property
    def high_blocks_pass(self) -> bool:
        """指示高严重度模型意见是否阻断通过。"""
        return bool(self.advisor.get("high_blocks_pass", False))

    def identity_payload(self) -> dict[str, Any]:
        """返回计算策略摘要前的规范化参数。"""
        return {
            "policy_id": self.policy_id,
            "version": self.version,
            "scope": self.scope,
            "limits": self.limits,
            "warnings_block_pass": self.warnings_block_pass,
            "advisor": self.advisor,
            "report_ttl_seconds": self.report_ttl_seconds,
        }

    @property
    def policy_digest(self) -> str:
        """返回完整策略参数的 SHA-256 摘要。"""
        return sha256_digest(self.identity_payload())

    def reference(self) -> dict[str, Any]:
        """返回报告中固定的策略引用。"""
        return {
            "id": self.policy_id,
            "version": self.version,
            "policy_digest": self.policy_digest,
            "rules_digest": self.rules_digest,
        }

    def catalog_item(self) -> dict[str, Any]:
        """返回给前端策略卡片的完整只读元数据。"""
        return {
            **self.reference(),
            "scope": self.scope,
            "warnings_block_pass": self.warnings_block_pass,
            "advisor": dict(self.advisor),
            "limits": dict(self.limits),
            "report_ttl_seconds": self.report_ttl_seconds,
        }


_COMMON_LIMITS = {
    "max_member_bytes": 65536,
    "max_snapshot_bytes": 2097152,
    "max_skill_members": 16,
}

STRUCTURE_V1 = Policy(
    policy_id="structure.v1",
    version=1,
    scope=SCOPE_SKILL_TEXT,
    limits=_COMMON_LIMITS,
    warnings_block_pass=False,
    advisor={"mode": "disabled"},
    report_ttl_seconds=86400,
)

REVIEWED_TEXT_V1 = Policy(
    policy_id="reviewed_text.v1",
    version=1,
    scope=SCOPE_SKILL_TEXT,
    limits={**_COMMON_LIMITS, "max_advisor_text_bytes": 49152},
    warnings_block_pass=False,
    advisor={
        "mode": "required",
        "max_findings": 20,
        "max_output_tokens": 2000,
        "timeout_seconds": 120,
        "high_blocks_pass": True,
    },
    report_ttl_seconds=86400,
)

POLICIES: tuple[Policy, ...] = (STRUCTURE_V1, REVIEWED_TEXT_V1)
POLICY_BY_ID = {policy.policy_id: policy for policy in POLICIES}


def get_policy(policy_id: str) -> Policy | None:
    """按稳定策略 ID 取得内置策略，未知 ID 返回 None。"""
    return POLICY_BY_ID.get(policy_id)
