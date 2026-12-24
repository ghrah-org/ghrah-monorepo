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
    for key in (
        "failure_causes",
        "failure_memory",
        "success_memory",
        "novel_knowledge",
    ):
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
    """检查单条成员记录能否进入补丁阶段，返回 V2–V8 原因码。

    返回空列表表示通过；每条检查只回答“这条记录能不能作为补丁证据”。V1
    （``record_id`` 非空且批内唯一）需要看整批记录，由 ``gate_records`` 负责。

    - V2：``member_key`` 必须和当前分析的成员一致。
    - V3：``role`` 只能是 P2 的 ``failure`` 或 P3 的 ``success``。
    - V4：``failure_memory`` / ``success_memory`` 各最多 3 条。
    - V5：每条 finding 必须带非空 ``evidence_turns``。
    - V6：``evidence_turns`` 必须是 ``[1, turn_count]`` 内的整数。
    - V7：``lean_path`` 的 turn 必须严格递增且在轨迹范围内。
    - V8：``success_memory`` 不能只是在复述成员当前文本。
    """
    reasons: list[str] = []
    # V2：防止把别的成员的经验写进当前成员的 records。
    if record.get("member_key") != member_key:
        reasons.append("V2")
    # V3：只接受 P2 失败分析或 P3 成功分析，其他角色不能参与补丁。
    if record.get("role") not in {"failure", "success"}:
        reasons.append("V3")
    # V4：教训/成功经验最多 3 条，避免一条轨迹被展开成一堆泛化条目。
    if len(record.get("failure_memory", [])) > 3 or len(record.get("success_memory", [])) > 3:
        reasons.append("V4")
    # V5/V6：每条 finding 必须能落到具体轮次，且轮次在轨迹范围内，
    # 否则后续无法复核这条经验来自哪里。两类问题分开累计，避免“第一条缺
    # evidence_turns”直接 break，导致后面越界轮次没有被发现。
    missing_evidence = False
    invalid_turns = False
    for item in _finding_items(record):
        turns = item.get("evidence_turns")
        if not isinstance(turns, list) or not turns:
            missing_evidence = True
            continue
        if any(not isinstance(turn, int) or turn < 1 or turn > turn_count for turn in turns):
            invalid_turns = True
    if missing_evidence:
        reasons.append("V5")
    if invalid_turns:
        reasons.append("V6")
    # V7：lean_path 是成功轨迹的压缩路径，轮次必须严格向前，不能倒退或越界；
    # 字段本身不是列表也视为非法路径。
    lean = record.get("lean_path", [])
    if not isinstance(lean, list):
        reasons.append("V7")
    else:
        previous = 0
        for item in lean:
            turn = item.get("turn") if isinstance(item, dict) else None
            if not isinstance(turn, int) or turn <= previous or turn > turn_count:
                reasons.append("V7")
                break
            previous = turn
    # V8：success_memory 若和成员当前文本高度重合，说明只是复述已有知识，
    # 没有新增信息；用字符 4-gram Jaccard > 0.8 作为“复述”的判定阈值。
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
        # V1 需要看整批：record_id 不能为空，也不能和前面的记录重复。
        record_id = str(record.get("record_id", ""))
        if not record_id or record_id in seen:
            reasons.append("V1")
        seen.add(record_id)
        if reasons:
            rejected.append({"record": record, "reasons": sorted(set(reasons))})
        else:
            accepted.append(record)
    return accepted, rejected
