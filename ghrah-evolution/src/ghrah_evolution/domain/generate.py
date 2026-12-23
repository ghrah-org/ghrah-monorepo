"""不调用模型的保守基线生成器；只消费目标归属的明确用户纠正。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .models import TargetRef


@dataclass(frozen=True, slots=True)
class Proposals:
    """生成器输出：有序提议与去重 warning。"""

    proposals: tuple[dict[str, Any], ...]
    warnings: tuple[str, ...] = ()


def generate_baseline(target: TargetRef, units: list[dict[str, Any]]) -> Proposals:
    """从目标 user_correction 单元取前五条有效纠正，生成至多一个候选。"""
    corrections: list[tuple[int, str]] = []
    for unit in units:
        if unit.get("kind") != "user_correction" or unit.get("target_member") != target.member:
            continue
        payload = unit.get("payload")
        if not isinstance(payload, dict):
            continue
        seq = payload.get("correction_seq")
        text = payload.get("correction_text")
        if isinstance(seq, int) and not isinstance(seq, bool) and isinstance(text, str):
            corrections.append((seq, text))
    seen: set[str] = set()
    items: list[str] = []
    evidence: list[int] = []
    warnings: list[str] = []
    omitted = 0
    for seq, raw in sorted(corrections, key=lambda entry: entry[0]):
        text = raw.strip()
        if text in seen:
            continue
        seen.add(text)
        if not text or "\n" in text or "\r" in text or len(text) > 200:
            warnings.append(f"BASELINE_ITEM_SKIPPED:{seq}")
            continue
        if len(items) >= 5:
            omitted += 1
            continue
        items.append(text)
        evidence.append(seq)
    if not items:
        return Proposals((), ("NO_USABLE_UNIT",))
    if omitted:
        warnings.append(f"BASELINE_ITEMS_OMITTED:{omitted}")
    diagnosis = f"来自 {len(items)} 条明确用户纠正的保守补充，需人工审核"
    return Proposals(
        (
            {
                "generator": "deterministic.v1",
                "diagnosis": diagnosis,
                "evidence_seqs": evidence,
                "draft": {"changes": [{"op": "append_guidance", "items": items}]},
            },
        ),
        tuple(warnings),
    )
