"""顾问网关请求、响应校验与结果归约；纯协议逻辑不读写数据库或发网络请求。"""

from __future__ import annotations

import json
from typing import Any

from ..domain.advisor import AdvisorInput, AdvisorProtocolError, parse_advisor_reply
from ..domain.models import sha256_digest
from ..domain.report import AdvisorOutcome
from ..ports import AdvisorInvocation, AdvisorRequest

_IN_FLIGHT = frozenset({"queued", "running"})
_TERMINAL = frozenset({"succeeded", "failed", "cancelled"})
_FAILURE_CODES = frozenset(
    {"MODEL_UNAVAILABLE", "MODEL_BUDGET_EXCEEDED", "MODEL_CANCELLED", "MODEL_FAILED"}
)


def encode_advisor_request(request: AdvisorRequest) -> str:
    """编码固定、脱敏后的请求；仅用于幂等重放与恢复，不包含任何凭据。"""
    return json.dumps(
        {
            "purpose": request.purpose,
            "system_prompt": request.system_prompt,
            "user_content": request.user_content,
            "response_schema": request.response_schema,
            "max_output_tokens": request.max_output_tokens,
            "timeout_seconds": request.timeout_seconds,
        },
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )


def advisor_request_digest(request_json: str) -> str:
    """为固定请求计算明文 SHA-256，用于同一检查的请求冲突检测。"""
    return sha256_digest(
        {"kind": "quality.advisor.request.v1", "request": json.loads(request_json)}
    )


def mapped_error_code(code: str | None) -> str:
    """把共享模型网关的错误码映射为质检报告可公开的稳定错误码。"""
    if code == "MODEL_TIMEOUT":
        return "ADVISOR_TIMEOUT"
    return code if code in _FAILURE_CODES else "MODEL_FAILED"


def failed_outcome(
    code: str,
    *,
    invocation_id: str | None = None,
    model: str | None = None,
    usage: dict[str, Any] | None = None,
) -> AdvisorOutcome:
    """构造不含模型原文与发现的失败顾问结果。"""
    clean_model = model if isinstance(model, str) and model else None
    clean_usage = usage if isinstance(usage, dict) else None
    return AdvisorOutcome(
        status="failed",
        model_call_id=invocation_id,
        error_code=code,
        model=clean_model,
        usage=clean_usage,
    )


def valid_invocation(value: object) -> bool:
    """校验网关返回的调用标识、状态和成功输出类型，拒绝错配或畸形对象。"""
    if not isinstance(value, AdvisorInvocation):
        return False
    if not isinstance(value.invocation_id, str) or not value.invocation_id:
        return False
    if len(value.invocation_id) > 256 or value.status not in _IN_FLIGHT | _TERMINAL:
        return False
    if value.status == "succeeded" and not isinstance(value.output_text, str):
        return False
    return value.status in _IN_FLIGHT | _TERMINAL


def parse_success(
    invocation_id: str,
    *,
    raw_text: str,
    model: str | None,
    usage: dict[str, Any] | None,
    inspection_id: str,
    members: tuple[AdvisorInput, ...],
    max_findings: int,
) -> AdvisorOutcome:
    """严格解析成功调用；输出不符 schema 时丢弃原文并归约为失败顾问结果。"""
    if not isinstance(invocation_id, str) or not invocation_id or len(invocation_id) > 256:
        return failed_outcome("BAD_MODEL_OUTPUT")
    if model is not None and (not isinstance(model, str) or not model or len(model) > 256):
        return failed_outcome("BAD_MODEL_OUTPUT", invocation_id=invocation_id, usage=usage)
    clean_usage = usage if isinstance(usage, dict) else None
    try:
        parsed = parse_advisor_reply(
            raw_text,
            inspection_id=inspection_id,
            members=members,
            max_findings=max_findings,
        )
    except AdvisorProtocolError:
        return failed_outcome(
            "BAD_MODEL_OUTPUT",
            invocation_id=invocation_id,
            model=model,
            usage=clean_usage,
        )
    return AdvisorOutcome(
        status="succeeded",
        model_call_id=invocation_id,
        model=model,
        usage=clean_usage,
        summary=parsed.summary,
        findings=parsed.findings,
    )


def terminal_outcome(
    invocation: AdvisorInvocation,
    *,
    inspection_id: str,
    members: tuple[AdvisorInput, ...],
    max_findings: int,
) -> AdvisorOutcome:
    """把网关终态调用归约为顾问结果；终止或失败都不会保留模型原文。"""
    if invocation.status == "succeeded":
        if not isinstance(invocation.output_text, str):
            return failed_outcome("BAD_MODEL_OUTPUT", invocation_id=invocation.invocation_id)
        return parse_success(
            invocation.invocation_id,
            raw_text=invocation.output_text,
            model=invocation.model,
            usage=invocation.usage,
            inspection_id=inspection_id,
            members=members,
            max_findings=max_findings,
        )
    code = (
        "MODEL_CANCELLED"
        if invocation.status == "cancelled"
        else mapped_error_code(invocation.error_code)
    )
    return failed_outcome(
        code,
        invocation_id=invocation.invocation_id,
        model=invocation.model if isinstance(invocation.model, str) else None,
        usage=invocation.usage if isinstance(invocation.usage, dict) else None,
    )
