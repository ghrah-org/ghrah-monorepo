# ruff: noqa: E501
"""自进化 Provider 动作的请求校验与线格式约束。"""

from __future__ import annotations

from typing import Any

from .domain.models import IDEMPOTENCY_KEY, TARGET_MEMBER, EvolutionError, is_digest
from .domain.policies import get_policy

RUN_STATUSES = frozenset(("queued", "running", "completed", "failed", "cancelled"))
MAX_NOTE = 500


def invalid(message: str) -> EvolutionError:
    """构造参数无效错误。"""
    return EvolutionError("INVALID_ARGUMENT", message)


def require_object(
    value: object,
    *,
    allowed: frozenset[str],
    required: frozenset[str] = frozenset(),
) -> dict[str, Any]:
    """要求请求是只含允许字段的 JSON 对象。"""
    if not isinstance(value, dict):
        raise invalid("请求体必须是 JSON 对象")
    unknown = sorted(key for key in value if key not in allowed)
    if unknown:
        raise invalid(f"未知字段: {', '.join(unknown)}")
    missing = sorted(required - set(value))
    if missing:
        raise invalid(f"缺少字段: {', '.join(missing)}")
    return value


def require_text(value: object, field: str, *, maximum: int = 256) -> str:
    """校验非空、长度有界且不含控制字符的标识文本。"""
    if not isinstance(value, str) or not value or len(value) > maximum:
        raise invalid(f"{field} 必须是长度 1..{maximum} 的字符串")
    if any(ord(char) < 0x20 or ord(char) == 0x7F for char in value):
        raise invalid(f"{field} 不得包含控制字符")
    return value


def require_key(value: object, field: str = "idempotency_key") -> str:
    """校验平台约定的幂等键格式。"""
    if not isinstance(value, str) or IDEMPOTENCY_KEY.fullmatch(value) is None:
        raise invalid(f"{field} 必须是 8..128 位 [A-Za-z0-9._:-]")
    return value


def require_revision(value: object, field: str = "expected_revision") -> int:
    """校验乐观并发修订号。"""
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise invalid(f"{field} 必须是正整数")
    return value


def require_note(value: object) -> str | None:
    """校验可空评审备注，去除首尾空白且不超过 500 字符。"""
    if value is None:
        return None
    if not isinstance(value, str):
        raise invalid("note 必须是字符串")
    note = value.strip()
    if len(note) > MAX_NOTE:
        raise invalid(f"note 不得超过 {MAX_NOTE} 字符")
    return note or None


def require_digest(value: object, field: str) -> str:
    """校验标准 SHA-256 摘要字符串。"""
    if not is_digest(value):
        raise invalid(f"{field} 必须是 sha256:<64位小写十六进制>")
    return str(value)


def require_source(value: object) -> dict[str, Any]:
    """校验固定执行代来源引用。"""
    source = require_object(
        value,
        allowed=frozenset(
            ("project_id", "agent_id", "branch_id", "execution_generation", "through_turn_id")
        ),
        required=frozenset(
            ("project_id", "agent_id", "branch_id", "execution_generation", "through_turn_id")
        ),
    )
    generation = source["execution_generation"]
    if (
        isinstance(generation, bool)
        or not isinstance(generation, int)
        or not 1 <= generation <= 10**9
    ):
        raise invalid("source.execution_generation 必须是 >=1 的整数")
    return {
        "project_id": require_text(source["project_id"], "source.project_id"),
        "agent_id": require_text(source["agent_id"], "source.agent_id"),
        "branch_id": require_text(source["branch_id"], "source.branch_id"),
        "execution_generation": generation,
        "through_turn_id": require_text(source["through_turn_id"], "source.through_turn_id"),
    }


def require_target(value: object) -> dict[str, str]:
    """校验固定目标为已发布 Ability 版本中的单个 SKILL.md 成员。"""
    target = require_object(
        value,
        allowed=frozenset(("kind", "id", "digest", "member")),
        required=frozenset(("kind", "id", "digest", "member")),
    )
    if target["kind"] != "ability_version":
        raise invalid("target.kind 只允许 ability_version")
    member = target["member"]
    if not isinstance(member, str) or TARGET_MEMBER.fullmatch(member) is None:
        raise invalid("target.member 必须匹配 skills/<name>/SKILL.md")
    return {
        "kind": "ability_version",
        "id": require_text(target["id"], "target.id"),
        "digest": require_digest(target["digest"], "target.digest"),
        "member": member,
    }


def submit_request(payload: object) -> dict[str, Any]:
    """解析并校验 run_submit 请求。"""
    request = require_object(
        payload,
        allowed=frozenset(("idempotency_key", "source", "target", "policy_id")),
        required=frozenset(("idempotency_key", "source", "target", "policy_id")),
    )
    policy_id = require_text(request["policy_id"], "policy_id", maximum=128)
    if get_policy(policy_id) is None:
        raise EvolutionError("POLICY_NOT_FOUND", "只能选择内置的自进化策略")
    return {
        "idempotency_key": require_key(request["idempotency_key"]),
        "source": require_source(request["source"]),
        "target": require_target(request["target"]),
        "policy_id": policy_id,
    }


def run_id_request(payload: object) -> dict[str, str]:
    """解析 run_get 请求。"""
    request = require_object(
        payload, allowed=frozenset(("run_id",)), required=frozenset(("run_id",))
    )
    return {"run_id": require_text(request["run_id"], "run_id")}


def cancel_request(payload: object) -> dict[str, Any]:
    """解析 run_cancel 请求。"""
    request = require_object(
        payload,
        allowed=frozenset(("run_id", "expected_revision", "idempotency_key")),
        required=frozenset(("run_id", "expected_revision", "idempotency_key")),
    )
    return {
        "run_id": require_text(request["run_id"], "run_id"),
        "expected_revision": require_revision(request["expected_revision"]),
        "idempotency_key": require_key(request["idempotency_key"]),
    }


def list_request(payload: object) -> dict[str, Any]:
    """解析 run_list 过滤与分页参数。"""
    request = require_object(
        payload,
        allowed=frozenset(("limit", "cursor", "status", "policy_id", "target_id")),
    )
    limit = request.get("limit", 30)
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 100:
        raise invalid("limit 必须是 1..100 的整数")
    cursor = request.get("cursor")
    if cursor is not None:
        if not isinstance(cursor, str) or not cursor.isascii() or not cursor.isdigit():
            raise EvolutionError("INVALID_CURSOR", "分页游标无效")
    status = request.get("status")
    if status is not None and status not in RUN_STATUSES:
        raise invalid("status 过滤值无效")
    policy_id = request.get("policy_id")
    if policy_id is not None:
        policy_id = require_text(policy_id, "policy_id", maximum=128)
    target_id = request.get("target_id")
    if target_id is not None:
        target_id = require_text(target_id, "target_id")
    return {
        "limit": limit,
        "cursor": cursor,
        "status": status,
        "policy_id": policy_id,
        "target_id": target_id,
    }


def candidate_get_request(payload: object) -> dict[str, str]:
    """解析 candidate_get 请求。"""
    request = require_object(
        payload,
        allowed=frozenset(("candidate_id",)),
        required=frozenset(("candidate_id",)),
    )
    return {"candidate_id": require_text(request["candidate_id"], "candidate_id")}


def reassess_request(payload: object) -> dict[str, Any]:
    """解析 candidate_reassess 请求。"""
    request = require_object(
        payload,
        allowed=frozenset(("candidate_id", "expected_revision", "idempotency_key")),
        required=frozenset(("candidate_id", "expected_revision", "idempotency_key")),
    )
    return {
        "candidate_id": require_text(request["candidate_id"], "candidate_id"),
        "expected_revision": require_revision(request["expected_revision"]),
        "idempotency_key": require_key(request["idempotency_key"]),
    }


def review_request(payload: object) -> dict[str, Any]:
    """解析 candidate_approve / candidate_reject 请求。"""
    request = require_object(
        payload,
        allowed=frozenset(
            (
                "candidate_id",
                "expected_revision",
                "expected_gate_digest",
                "idempotency_key",
                "note",
            )
        ),
        required=frozenset(
            ("candidate_id", "expected_revision", "expected_gate_digest", "idempotency_key")
        ),
    )
    return {
        "candidate_id": require_text(request["candidate_id"], "candidate_id"),
        "expected_revision": require_revision(request["expected_revision"]),
        "expected_gate_digest": require_digest(
            request["expected_gate_digest"], "expected_gate_digest"
        ),
        "idempotency_key": require_key(request["idempotency_key"]),
        "note": require_note(request.get("note")),
    }


def publish_request(payload: object) -> dict[str, Any]:
    """解析 candidate_publish 请求；发布沿用文档的 gate_digest 字段名。"""
    request = require_object(
        payload,
        allowed=frozenset(
            ("candidate_id", "expected_revision", "gate_digest", "review_id", "idempotency_key")
        ),
        required=frozenset(
            ("candidate_id", "expected_revision", "gate_digest", "review_id", "idempotency_key")
        ),
    )
    return {
        "candidate_id": require_text(request["candidate_id"], "candidate_id"),
        "expected_revision": require_revision(request["expected_revision"]),
        "gate_digest": require_digest(request["gate_digest"], "gate_digest"),
        "review_id": require_text(request["review_id"], "review_id"),
        "idempotency_key": require_key(request["idempotency_key"]),
    }
