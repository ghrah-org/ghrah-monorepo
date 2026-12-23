"""从脱敏的固定证据前缀抽取可审计的经验单元。"""

from __future__ import annotations

import re
from typing import Any

from .models import TargetRef

EXTRACTOR_VERSION = "extractor.v1"
_CJK_CUE = re.compile(
    r"(?:^|[。！？!?；;\n])\s*(以后(?!台|端|勤|续|果|来|面|方)|下次|不要|别再|应当|必须|而不是)"
)
_EN_CUE = re.compile(r"(?i)\b(from now on|don't|do not|never|always|you should|instead)\b")


def _correction_cue(text: str) -> str | None:
    matched = _CJK_CUE.search(text)
    if matched is not None:
        return matched.group(1)
    matched = _EN_CUE.search(text)
    return matched.group(1).lower() if matched is not None else None


def _target_member(item: dict[str, Any], target: TargetRef) -> str | None:
    applied = item.get("applied_members")
    if not isinstance(applied, list):
        return None
    for member in applied:
        if (
            isinstance(member, dict)
            and member.get("ability_version_id") == target.version_id
            and member.get("digest") == target.digest
            and member.get("member") == target.member
        ):
            return target.member
    return None


def _message_unit(
    previous: dict[str, Any] | None, current: dict[str, Any], target: TargetRef
) -> dict[str, Any] | None:
    if current.get("role") != "user" or not isinstance(current.get("text"), str):
        return None
    if previous is None or previous.get("role") != "assistant":
        return None
    if previous.get("turn_id") == current.get("turn_id"):
        return None
    before = previous.get("text")
    if not isinstance(before, str):
        return None
    cue = _correction_cue(current["text"])
    if cue is None:
        return None
    member = _target_member(previous, target)
    correction_seq = current["seq"]
    return {
        "kind": "user_correction",
        "target": member is not None,
        "target_member": member,
        "evidence_seqs": [previous["seq"], correction_seq],
        "payload": {
            "target_member": member,
            "before_assistant_seq": previous["seq"],
            "correction_seq": correction_seq,
            "before_excerpt": before[-600:],
            "correction_text": current["text"][:1200],
            "matched_cue": cue,
        },
    }


def extract_units(items: list[dict[str, Any]], target: TargetRef) -> list[dict[str, Any]]:
    """提取 v1 的用户纠正与工具错误恢复单元，不调用模型或执行被检文本。"""
    units: list[dict[str, Any]] = []
    previous_message: dict[str, Any] | None = None
    last_assistant: dict[str, Any] | None = None
    for index, item in enumerate(items):
        if item.get("kind") == "message":
            unit = _message_unit(previous_message, item, target)
            if unit is not None:
                units.append(unit)
            previous_message = item
            if item.get("role") == "assistant":
                last_assistant = item
            continue
        if item.get("kind") != "tool_result" or item.get("status") != "error":
            continue
        boundary = next(
            (
                later
                for later in range(index + 1, len(items))
                if items[later].get("kind") == "message" and items[later].get("role") == "user"
            ),
            len(items),
        )
        recoveries = [
            later
            for later in items[index + 1 : boundary]
            if later.get("kind") == "tool_result"
            and later.get("status") == "ok"
            and later.get("tool_name") == item.get("tool_name")
            and later.get("call_id") != item.get("call_id")
        ]
        if not recoveries:
            continue
        member = _target_member(last_assistant, target) if last_assistant is not None else None
        recovery_seqs = [recovery["seq"] for recovery in recoveries]
        units.append(
            {
                "kind": "tool_error_recovered",
                "target": member is not None,
                "target_member": member,
                "evidence_seqs": [item["seq"], *recovery_seqs],
                "payload": {
                    "target_member": member,
                    "error_seq": item["seq"],
                    "recovery_seqs": recovery_seqs,
                    "tool_name": item.get("tool_name"),
                    "call_id_error": item.get("call_id"),
                    "call_id_recovery": recoveries[0].get("call_id"),
                },
            }
        )
    return sorted(units, key=lambda unit: (unit["kind"], min(unit["evidence_seqs"])))
