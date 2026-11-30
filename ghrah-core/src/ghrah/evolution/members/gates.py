# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""M6 记录集门禁 V1–V8。

门禁只决定记录能否进入补丁阶段；被拒记录不删除，附原因返回。
"""

from __future__ import annotations

from typing import Any

__all__ = ["gate_records", "jaccard_4gram", "validate_record"]


def _text_4grams(text: str) -> set[str]:
    chars = "".join(text.split())
    return {chars[index : index + 4] for index in range(max(0, len(chars) - 3))}


def jaccard_4gram(left: str, right: str) -> float:
    """段落级字符 4-gram Jaccard；空集按 0。"""
    a = _text_4grams(left)
    b = _text_4grams(right)
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def _finding_items(record: dict[str, Any]) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for key in ("failure_causes", "failure_memory", "success_memory", "novel_knowledge"):
        value = record.get(key)
        if isinstance(value, list):
            items.extend(item for item in value if isinstance(item, dict))
    return items


def validate_record(
    record: dict[str, Any],
    *,
    member_key: str,
    turn_count: int,
    base_text: str,
) -> list[str]:
    """返回原因码列表；空表示通过。"""
    reasons: list[str] = []
    if record.get("member_key") != member_key:
        reasons.append("V2")
    if record.get("role") not in {"failure", "success"}:
        reasons.append("V3")
    if len(record.get("failure_memory", [])) > 3 or len(record.get("success_memory", [])) > 3:
        reasons.append("V4")
    for item in _finding_items(record):
        turns = item.get("evidence_turns")
        if not isinstance(turns, list) or not turns:
            reasons.append("V5")
            break
        if any(not isinstance(turn, int) or turn < 1 or turn > turn_count for turn in turns):
            reasons.append("V6")
            break
    lean = record.get("lean_path", [])
    if isinstance(lean, list):
        previous = 0
        for item in lean:
            turn = item.get("turn") if isinstance(item, dict) else None
            if not isinstance(turn, int) or turn <= previous or turn > turn_count:
                reasons.append("V7")
                break
            previous = turn
    duplicate = " ".join(
        str(item.get("content", ""))
        for item in record.get("success_memory", [])
        if isinstance(item, dict)
    )
    if duplicate and jaccard_4gram(duplicate, base_text) > 0.8:
        reasons.append("V8")
    return sorted(set(reasons))


def gate_records(
    records: list[dict[str, Any]],
    *,
    member_key: str,
    turn_count: int,
    base_text: str,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """批量门禁；V1 在批内检查，其余逐条检查。"""
    accepted: list[dict[str, Any]] = []
    rejected: list[dict[str, Any]] = []
    seen: set[str] = set()
    for record in records:
        reasons = validate_record(
            record,
            member_key=member_key,
            turn_count=turn_count,
            base_text=base_text,
        )
        record_id = str(record.get("record_id", ""))
        if not record_id or record_id in seen:
            reasons.append("V1")
        seen.add(record_id)
        if reasons:
            rejected.append({"record": record, "reasons": sorted(set(reasons))})
        else:
            accepted.append(record)
    return accepted, rejected
