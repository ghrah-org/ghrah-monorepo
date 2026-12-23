"""代码发布时固定的自进化策略；调用方只能选择内置策略 ID。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .models import sha256_digest

EXTRACTION_VERSION = "extractor.v1"
REDACTION_VERSION = "redaction.v1"
TRUSTED_QUALITY_POLICIES = {
    ("structure.v1", 1): "sha256:c5489ba5b6dce01cdeab55ecd9320b6447f2edcf0b4771310d7b03ff6b2fb366",
    (
        "reviewed_text.v1",
        1,
    ): "sha256:8fd1b73fd05c00f91d43cfc4764bf6b2c5fa8d4b818ad8ab34b6cf747f5f3742",
}
TRUSTED_QUALITY_RULES = {
    "structure.v1": "sha256:827b545e97112fee65901ec9cbea12751d56e8726ef48a5a6b6f263719c70011",
    "reviewed_text.v1": "sha256:827b545e97112fee65901ec9cbea12751d56e8726ef48a5a6b6f263719c70011",
}


@dataclass(frozen=True, slots=True)
class PolicySpec:
    """内置策略的不可变参数集合。"""

    policy_id: str
    version: int
    generator: str
    max_candidates: int
    quality_policy_id: str
    fallback_generator: str | None = None
    prompt_version: str | None = None
    model_purpose: str | None = None
    max_model_input_bytes: int | None = None
    max_output_tokens: int | None = None
    timeout_seconds: int | None = None

    def identity_payload(self) -> dict[str, Any]:
        """返回计算策略摘要前的完整规范参数。"""
        return {
            "id": self.policy_id,
            "version": self.version,
            "extraction_version": EXTRACTION_VERSION,
            "redaction_version": REDACTION_VERSION,
            "generator": self.generator,
            "max_candidates": self.max_candidates,
            "fallback_generator": self.fallback_generator,
            "prompt_version": self.prompt_version,
            "model_purpose": self.model_purpose,
            "max_model_input_bytes": self.max_model_input_bytes,
            "max_output_tokens": self.max_output_tokens,
            "timeout_seconds": self.timeout_seconds,
            "quality_policy_id": self.quality_policy_id,
        }

    @property
    def policy_digest(self) -> str:
        """返回策略参数的规范化 SHA-256 摘要。"""
        return sha256_digest(self.identity_payload())

    def item(self) -> dict[str, object]:
        """返回 policy_list 的只读线格式，省略未使用的模型参数。"""
        payload = self.identity_payload()
        result: dict[str, object] = {
            "id": self.policy_id,
            "version": self.version,
            "policy_digest": self.policy_digest,
            "extraction_version": EXTRACTION_VERSION,
            "redaction_version": REDACTION_VERSION,
            "generator": self.generator,
            "max_candidates": self.max_candidates,
            "quality_policy_id": self.quality_policy_id,
        }
        for key in (
            "fallback_generator",
            "prompt_version",
            "model_purpose",
            "max_model_input_bytes",
            "max_output_tokens",
            "timeout_seconds",
        ):
            value = payload[key]
            if value is not None:
                result[key] = value
        return result

    def reference(self) -> dict[str, object]:
        """返回运行中固定的策略身份。"""
        return {"id": self.policy_id, "version": self.version, "policy_digest": self.policy_digest}


DETERMINISTIC_V1 = PolicySpec(
    policy_id="deterministic.v1",
    version=1,
    generator="deterministic.v1",
    max_candidates=1,
    quality_policy_id="structure.v1",
)
ASSISTED_V1 = PolicySpec(
    policy_id="assisted.v1",
    version=1,
    generator="model.v1",
    max_candidates=3,
    quality_policy_id="reviewed_text.v1",
    fallback_generator="deterministic.v1",
    prompt_version="propose.v1",
    model_purpose="evolution.propose.v1",
    max_model_input_bytes=98304,
    max_output_tokens=4500,
    timeout_seconds=180,
)
POLICIES = (DETERMINISTIC_V1, ASSISTED_V1)


def get_policy(policy_id: object) -> PolicySpec | None:
    """按稳定策略 ID 返回内置策略；非字符串或未知值返回 None。"""
    if not isinstance(policy_id, str):
        return None
    return next((policy for policy in POLICIES if policy.policy_id == policy_id), None)


def policy_list() -> list[dict[str, object]]:
    """返回按稳定顺序排列的策略目录。"""
    return [policy.item() for policy in POLICIES]
