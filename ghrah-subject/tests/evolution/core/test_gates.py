# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""M6 记录集门禁 V1–V8。"""

from __future__ import annotations

from ghrah.subject.evolution.core import gate_records, jaccard_4gram, validate_record


def _record(record_id: str = "r1") -> dict:
    return {
        "record_id": record_id,
        "member_key": "demo",
        "role": "failure",
        "failure_causes": [{"title": "缺少校验", "evidence_turns": [1], "confidence": "high"}],
        "failure_memory": [{"title": "先校验", "content": "调用前校验入参", "evidence_turns": [1]}],
        "success_memory": [],
        "lean_path": [],
        "out_of_scope": [],
    }


def test_valid_record_passes() -> None:
    assert validate_record(_record(), member_key="demo", turn_count=3, base_text="# Demo") == []


def test_gate_rejects_wrong_member_role_and_evidence() -> None:
    record = _record()
    record["member_key"] = "other"
    record["role"] = "unknown"
    record["failure_causes"][0]["evidence_turns"] = []
    assert {"V2", "V3", "V5"}.issubset(
        set(validate_record(record, member_key="demo", turn_count=3, base_text="# Demo"))
    )


def test_gate_rejects_out_of_range_and_lean_path() -> None:
    record = _record()
    record["failure_causes"][0]["evidence_turns"] = [9]
    record["lean_path"] = [{"turn": 3}, {"turn": 2}]
    reasons = validate_record(record, member_key="demo", turn_count=3, base_text="# Demo")
    assert "V6" in reasons
    assert "V7" in reasons


def test_gate_rejects_too_many_memories() -> None:
    record = _record()
    record["failure_memory"] = [
        {"title": str(index), "content": "x", "evidence_turns": [1]} for index in range(4)
    ]
    assert "V4" in validate_record(record, member_key="demo", turn_count=3, base_text="# Demo")


def test_gate_rejects_duplicate_success_memory() -> None:
    record = _record()
    record["role"] = "success"
    record["failure_causes"] = []
    record["failure_memory"] = []
    record["success_memory"] = [
        {"title": "重复", "content": "调用前校验入参", "evidence_turns": [1]}
    ]
    assert "V8" in validate_record(
        record,
        member_key="demo",
        turn_count=3,
        base_text="调用前校验入参",
    )


def test_gate_records_rejects_duplicate_ids() -> None:
    accepted, rejected = gate_records(
        [_record("r1"), _record("r1")],
        member_key="demo",
        turn_count=3,
        base_text="# Demo",
    )
    assert len(accepted) == 1
    assert len(rejected) == 1
    assert rejected[0]["reasons"] == ["V1"]


def test_jaccard_4gram() -> None:
    assert jaccard_4gram("调用前校验入参", "调用前校验入参") == 1.0
    assert jaccard_4gram("abcd", "wxyz") == 0.0
