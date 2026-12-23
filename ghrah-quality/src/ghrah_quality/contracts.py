"""质检对外请求校验、错误模型与规范化摘要。"""

from __future__ import annotations

import re
from typing import Any

from .domain.models import SubjectRef, canonical_bytes, is_digest, sha256_digest

ACTIONS = (
    "inspection_submit",
    "inspection_get",
    "inspection_list",
    "inspection_cancel",
    "policy_list",
)
IDEMPOTENCY_KEY = re.compile(r"^[A-Za-z0-9._:-]{8,128}$")
INSPECTION_STATUSES = ("queued", "running", "succeeded", "failed", "cancelled")
VERDICTS = ("pass", "reject", "inconclusive")
TERMINAL_STATUSES = frozenset(("succeeded", "failed", "cancelled"))


class QualityError(Exception):
    """可映射为 ProviderFault 的业务拒绝。"""

    def __init__(self, code: str, message: str, *, details: dict[str, object] | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details or {}


def _invalid(message: str) -> QualityError:
    return QualityError("INVALID_ARGUMENT", message)


def require_object(value: object, allowed: frozenset[str]) -> dict[str, Any]:
    """只接受 JSON 对象，并拒绝未声明的字段。"""
    if not isinstance(value, dict):
        raise _invalid("请求必须是 JSON 对象")
    unknown = set(value) - allowed
    if unknown:
        raise _invalid(f"存在未知字段：{', '.join(sorted(map(str, unknown)))}")
    return value


def require_key(payload: dict[str, Any], key: str) -> str:
    """校验幂等键格式。"""
    value = payload.get(key)
    if not isinstance(value, str) or IDEMPOTENCY_KEY.fullmatch(value) is None:
        raise _invalid("idempotency_key 必须是 8..128 位 ASCII 字母、数字或 . _ : -")
    return value


def require_id(payload: dict[str, Any], key: str) -> str:
    """校验非空、长度受限的标识字符串。"""
    value = payload.get(key)
    if not isinstance(value, str) or not 1 <= len(value) <= 256 or any(ord(c) < 32 for c in value):
        raise _invalid(f"{key} 必须是非空标识字符串")
    return value


def parse_subject(value: object) -> SubjectRef:
    """校验完整受检引用；摘要必须为完整 sha256。"""
    raw = require_object(value, frozenset(("kind", "id", "digest")))
    kind = raw.get("kind")
    if not isinstance(kind, str) or kind not in ("ability_candidate", "ability_version"):
        raise QualityError("UNSUPPORTED_SUBJECT_KIND", "仅支持暂存候选或已发布版本")
    identifier = raw.get("id")
    if not isinstance(identifier, str) or not 1 <= len(identifier) <= 128:
        raise _invalid("subject.id 必须是非空标识字符串")
    digest = raw.get("digest")
    if not isinstance(digest, str) or not is_digest(digest):
        raise _invalid("subject.digest 必须是完整的小写 sha256:<64 位十六进制>")
    return SubjectRef(kind, identifier, digest)


def submit_request(payload: object) -> tuple[str, SubjectRef, str, str]:
    """校验 inspection_submit 并返回幂等键、引用、策略和请求摘要。"""
    raw = require_object(payload, frozenset(("idempotency_key", "subject", "policy_id")))
    key = require_key(raw, "idempotency_key")
    subject = parse_subject(raw.get("subject"))
    policy_id = raw.get("policy_id")
    if not isinstance(policy_id, str) or not 1 <= len(policy_id) <= 64:
        raise _invalid("policy_id 必须是非空策略标识")
    semantic = {"subject": subject.to_dict(), "policy_id": policy_id}
    return key, subject, policy_id, sha256_digest(semantic)


def get_request(payload: object) -> str:
    """校验 inspection_get。"""
    raw = require_object(payload, frozenset(("inspection_id",)))
    return require_id(raw, "inspection_id")


def cancel_request(payload: object) -> tuple[str, int, str, str]:
    """校验 inspection_cancel 并计算规范化请求摘要。"""
    raw = require_object(
        payload, frozenset(("inspection_id", "expected_revision", "idempotency_key"))
    )
    inspection_id = require_id(raw, "inspection_id")
    revision = raw.get("expected_revision")
    if isinstance(revision, bool) or not isinstance(revision, int) or revision < 1:
        raise _invalid("expected_revision 必须是正整数")
    key = require_key(raw, "idempotency_key")
    semantic = {"inspection_id": inspection_id, "expected_revision": revision}
    return inspection_id, revision, key, sha256_digest(semantic)


def _optional_filter(raw: dict[str, Any], key: str, allowed: tuple[str, ...]) -> str | None:
    value = raw.get(key)
    if value is None:
        return None
    if not isinstance(value, str) or value not in allowed:
        raise _invalid(f"{key} 取值无效")
    return value


def _optional_text(raw: dict[str, Any], key: str) -> str | None:
    value = raw.get(key)
    if value is None:
        return None
    if not isinstance(value, str) or not 1 <= len(value) <= 128:
        raise _invalid(f"{key} 必须是非空字符串")
    return value


def list_request(payload: object) -> dict[str, object]:
    """校验 inspection_list 的过滤、排序游标和分页大小。"""
    raw = require_object(
        payload,
        frozenset(("limit", "cursor", "status", "verdict", "policy_id", "subject_id")),
    )
    limit = raw.get("limit", 30)
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 100:
        raise _invalid("limit 必须是 1..100 的整数")
    cursor = raw.get("cursor")
    if cursor is not None and not isinstance(cursor, str):
        raise _invalid("cursor 必须是不透明字符串或 null")
    return {
        "limit": limit,
        "cursor": cursor,
        "status": _optional_filter(raw, "status", INSPECTION_STATUSES),
        "verdict": _optional_filter(raw, "verdict", VERDICTS),
        "policy_id": _optional_text(raw, "policy_id"),
        "subject_id": _optional_text(raw, "subject_id"),
    }


def filter_digest(filters: dict[str, object]) -> str:
    """为列表过滤条件生成游标绑定摘要。"""
    stable = {key: filters[key] for key in ("status", "verdict", "policy_id", "subject_id")}
    return sha256_digest(stable)


def canonical_json(value: object) -> str:
    """测试和存储使用的规范化 JSON 文本。"""
    return canonical_bytes(value).decode("utf-8")
