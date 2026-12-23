"""经验单元只按公开线索与真实归属抽取。"""

from ghrah_evolution.domain.extract import _correction_cue, extract_units
from ghrah_evolution.domain.models import TargetRef

TARGET = TargetRef("ver_1", "sha256:" + "1" * 64, "skills/demo/SKILL.md")
OTHER = TargetRef("ver_2", "sha256:" + "2" * 64, "skills/other/SKILL.md")
APPLIED = [{"ability_version_id": "ver_1", "digest": TARGET.digest, "member": TARGET.member}]


def _message(seq: int, role: str, turn: str, text: str, applied: list | None = None) -> dict:
    result = {"seq": seq, "kind": "message", "role": role, "turn_id": turn, "text": text}
    if applied is not None:
        result["applied_members"] = applied
    return result


def test_explicit_cues_require_sentence_start_or_english_word_boundary() -> None:
    assert _correction_cue("以后请先给结论") == "以后"
    assert _correction_cue("收到。下次不要省略步骤") == "下次"
    assert _correction_cue("From now on, answer in tables") == "from now on"
    assert _correction_cue("以后台任务处理") is None
    assert _correction_cue("这只是一个 instead 字符串") == "instead"


def test_user_correction_requires_previous_assistant_different_turn_and_matching_target() -> None:
    items = [
        _message(1, "assistant", "t1", "长回答" * 100, APPLIED),
        {"seq": 2, "kind": "tool_call", "turn_id": "t2", "tool_name": "read"},
        _message(3, "user", "t2", "  以后回答先给结论。"),
        _message(4, "assistant", "t2", "好的", []),
        _message(5, "user", "t3", "普通追问，没有线索"),
        _message(6, "assistant", "t3", "其他", [{"ability_version_id": "ver_2"}]),
        _message(7, "user", "t4", "Next time please answer in English; instead use bullets"),
    ]
    units = extract_units(items, TARGET)
    corrections = [unit for unit in units if unit["kind"] == "user_correction"]
    assert len(corrections) == 2
    unit = corrections[0]
    assert unit["target"] is True
    assert unit["target_member"] == TARGET.member
    assert unit["evidence_seqs"] == [1, 3]
    assert unit["payload"]["before_excerpt"] == ("长回答" * 100)[-600:]
    assert unit["payload"]["correction_seq"] == 3
    assert unit["payload"]["matched_cue"] == "以后"
    assert corrections[1]["target"] is False
    assert corrections[1]["payload"]["matched_cue"] == "instead"


def test_correction_for_other_version_is_retained_without_target() -> None:
    other_applied = [
        {"ability_version_id": "ver_2", "digest": OTHER.digest, "member": OTHER.member}
    ]
    units = extract_units(
        [
            _message(1, "assistant", "t1", "旧回答", other_applied),
            _message(2, "user", "t2", "不要这样做"),
        ],
        TARGET,
    )
    assert units[0]["target"] is False
    assert units[0]["target_member"] is None
    assert units[0]["payload"]["before_excerpt"] == "旧回答"


def test_tool_error_recovery_requires_different_call_and_same_tool_before_next_user() -> None:
    items = [
        _message(1, "assistant", "t1", "尝试读取", APPLIED),
        {"seq": 2, "kind": "tool_call", "turn_id": "t1", "call_id": "c1", "tool_name": "read"},
        {
            "seq": 3,
            "kind": "tool_result",
            "turn_id": "t1",
            "call_id": "c1",
            "tool_name": "read",
            "status": "error",
        },
        {
            "seq": 4,
            "kind": "tool_result",
            "turn_id": "t1",
            "call_id": "c1",
            "tool_name": "read",
            "status": "ok",
        },
        {
            "seq": 5,
            "kind": "tool_result",
            "turn_id": "t1",
            "call_id": "c2",
            "tool_name": "write",
            "status": "ok",
        },
        {
            "seq": 6,
            "kind": "tool_result",
            "turn_id": "t1",
            "call_id": "c3",
            "tool_name": "read",
            "status": "ok",
        },
        _message(7, "user", "t2", "继续"),
        {
            "seq": 8,
            "kind": "tool_result",
            "turn_id": "t2",
            "call_id": "c4",
            "tool_name": "read",
            "status": "error",
        },
        {
            "seq": 9,
            "kind": "tool_result",
            "turn_id": "t2",
            "call_id": "c5",
            "tool_name": "read",
            "status": "ok",
        },
    ]
    units = extract_units(items, TARGET)
    recovered = [unit for unit in units if unit["kind"] == "tool_error_recovered"]
    assert len(recovered) == 2
    assert recovered[0]["target"] is True
    assert recovered[1]["evidence_seqs"] == [8, 9]
    assert recovered[0]["payload"] == {
        "target_member": TARGET.member,
        "error_seq": 3,
        "recovery_seqs": [6],
        "tool_name": "read",
        "call_id_error": "c1",
        "call_id_recovery": "c3",
    }


def test_extract_units_are_sorted_by_kind_then_minimum_seq() -> None:
    items = [
        _message(1, "assistant", "t0", "原回答", APPLIED),
        {"seq": 2, "kind": "tool_result", "tool_name": "x", "call_id": "a", "status": "error"},
        {"seq": 3, "kind": "tool_result", "tool_name": "x", "call_id": "b", "status": "ok"},
        _message(4, "user", "t1", "以后要检查结果"),
    ]
    units = extract_units(items, TARGET)
    assert [unit["kind"] for unit in units] == ["tool_error_recovered", "user_correction"]
