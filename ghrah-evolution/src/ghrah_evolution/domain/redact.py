"""进入领域与持久层之前的确定性脱敏；永不保留替换前文本。"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

CATEGORIES = (
    "private_key",
    "bearer_token",
    "api_key",
    "url_userinfo",
    "url_token",
    "credential",
)
_PEM = re.compile(
    r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----.*?-----END [A-Z0-9 ]*PRIVATE KEY-----",
    re.DOTALL,
)
_BEARER = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]{8,}")
_API_KEY = re.compile(r"\bsk-[A-Za-z0-9_-]{12,}\b")
_URL_USERINFO = re.compile(r"(?i)\b([a-z][a-z0-9+.-]*://)([^/\s:@]+):([^/\s@]+)@")
_URL_TOKEN = re.compile(
    r"(?i)([?&](?:access_token|refresh_token|token|api[_-]?key|key|secret|sig|signature|auth)=)[^&#\s]+"
)
_CREDENTIAL = re.compile(
    r"""(?ix)(?P<key>["']?\b(?:password|passwd|token|secret|api[_-]?key)\b["']?)(?P<sep>\s*[:=]\s*)(?P<value>"[^"]*"|'[^']*'|[^\s,;]+)"""
)


def _credential_replace(match: re.Match[str]) -> str:
    value = match.group("value")
    if "[REDACTED:" in value:
        return match.group(0)
    return f"{match.group('key')}{match.group('sep')}[REDACTED:credential]"


def redact_text(text: str) -> tuple[str, dict[str, int]]:
    """按固定顺序脱敏一段文本，并返回命中类别计数。"""
    counts: dict[str, int] = {}
    current = text
    rules: tuple[tuple[str, re.Pattern[str], Any], ...] = (
        ("private_key", _PEM, "[REDACTED:private_key]"),
        ("bearer_token", _BEARER, "Bearer [REDACTED:bearer_token]"),
        ("api_key", _API_KEY, "[REDACTED:api_key]"),
        (
            "url_userinfo",
            _URL_USERINFO,
            lambda match: f"{match.group(1)}[REDACTED:url_userinfo]@",
        ),
        ("url_token", _URL_TOKEN, None),
        ("credential", _CREDENTIAL, _credential_replace),
    )
    for category, pattern, replacement in rules:
        if category == "url_token":
            current, count = pattern.subn(r"\1[REDACTED:url_token]", current)
        elif category == "credential":
            count = sum(
                1 for match in pattern.finditer(current) if replacement(match) != match.group(0)
            )
            current = pattern.sub(replacement, current)
        else:
            current, count = pattern.subn(replacement, current)
        if count:
            counts[category] = count
    return current, counts


@dataclass(frozen=True, slots=True)
class RedactionOutcome:
    """一次条目脱敏的结果与可审计计数。"""

    value: dict[str, Any]
    counts: dict[str, int]

    @property
    def total(self) -> int:
        """返回所有类别的命中总数。"""
        return sum(self.counts.values())


def redact_item(item: dict[str, Any]) -> RedactionOutcome:
    """递归脱敏单个证据条目的文本值，保留结构字段与稳定序号。"""
    totals: dict[str, int] = {}

    def visit(value: Any) -> Any:
        if isinstance(value, str):
            redacted, counts = redact_text(value)
            for category, count in counts.items():
                totals[category] = totals.get(category, 0) + count
            return redacted
        if isinstance(value, list):
            return [visit(child) for child in value]
        if isinstance(value, dict):
            return {str(key): visit(child) for key, child in value.items()}
        return value

    sanitized = visit(item)
    if not isinstance(sanitized, dict):
        raise TypeError("证据条目必须是对象")
    return RedactionOutcome(sanitized, totals)
