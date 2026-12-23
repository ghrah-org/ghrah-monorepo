"""文本补丁只修改目标 frontmatter 或正文尾部，不改其他文件或执行内容。"""

import hashlib

import pytest
from ghrah_evolution.domain.generate import generate_baseline
from ghrah_evolution.domain.materialize import MARKER, MaterializeError, materialize
from ghrah_evolution.domain.models import TargetRef

MEMBER = "skills/demo/SKILL.md"
BASELINE = (
    b"---\n"
    b"name: demo\n"
    b"description: Old description\n"
    b"license: Apache-2.0\n"
    b"---\n"
    b"# Demo\n\n"
    b"Answer concisely.\n"
)


def test_append_guidance_keeps_body_prefix_adds_marker_and_valid_diff() -> None:
    result = materialize(
        BASELINE,
        MEMBER,
        {"changes": [{"op": "append_guidance", "items": ["  first rule  ", "second rule"]}]},
    )
    text = result.text_bytes.decode()
    assert text.endswith(
        f"# Demo\n\nAnswer concisely.\n\n{MARKER}\n## 实践补充\n\n- first rule\n- second rule\n"
    )
    assert result.changed_paths == (MEMBER,)
    assert result.patched_sha256 == hashlib.sha256(result.text_bytes).hexdigest()
    assert result.diff.startswith(f"--- a/{MEMBER}\n+++ b/{MEMBER}\n@@")
    assert "- second rule" in result.diff


def test_append_does_not_repeat_existing_bullet_but_adds_only_fresh() -> None:
    once = materialize(
        BASELINE, MEMBER, {"changes": [{"op": "append_guidance", "items": ["first rule"]}]}
    ).text_bytes
    with pytest.raises(MaterializeError) as excinfo:
        materialize(once, MEMBER, {"changes": [{"op": "append_guidance", "items": ["first rule"]}]})
    assert excinfo.value.code == "DUPLICATE_GUIDANCE"
    twice = materialize(
        once,
        MEMBER,
        {
            "changes": [
                {"op": "append_guidance", "items": ["first rule", "second rule", "second rule"]}
            ]
        },
    ).text_bytes.decode()
    assert twice.count(MARKER) == 2
    assert twice.count("- first rule") == 1
    assert twice.count("- second rule") == 1


def test_set_description_preserves_key_order_and_body_bytes() -> None:
    result = materialize(
        BASELINE,
        MEMBER,
        {"changes": [{"op": "set_description", "value": "  New concise description  "}]},
    )
    text = result.text_bytes.decode()
    assert text.startswith(
        "---\nname: demo\ndescription: New concise description\nlicense: Apache-2.0\n---\n"
    )
    assert text.split("---\n", 2)[2].encode() == BASELINE.split(b"---\n", 2)[2]
    assert "Old description" in result.diff


def test_both_operations_apply_description_then_guidance() -> None:
    result = materialize(
        BASELINE,
        MEMBER,
        {
            "changes": [
                {"op": "append_guidance", "items": ["rule"]},
                {"op": "set_description", "value": "Changed"},
            ]
        },
    )
    text = result.text_bytes.decode()
    assert "description: Changed\n" in text
    assert text.endswith(f"{MARKER}\n## 实践补充\n\n- rule\n")


@pytest.mark.parametrize(
    ("item", "code"),
    [
        ("line1\nline2", "INVALID_GUIDANCE"),
        ("x" * 201, "INVALID_GUIDANCE"),
        ("", "INVALID_GUIDANCE"),
    ],
)
def test_invalid_guidance_rejected(item: str, code: str) -> None:
    with pytest.raises(MaterializeError) as excinfo:
        materialize(BASELINE, MEMBER, {"changes": [{"op": "append_guidance", "items": [item]}]})
    assert excinfo.value.code == code


def test_rejects_non_target_namespace_duplicate_ops_unknown_ops_and_budget() -> None:
    for member in ("other/demo/SKILL.md", "skills/demo/README.md", "skills/Demo/SKILL.md"):
        with pytest.raises(MaterializeError):
            materialize(BASELINE, member, {"changes": [{"op": "append_guidance", "items": ["x"]}]})
    with pytest.raises(MaterializeError):
        materialize(
            BASELINE,
            MEMBER,
            {
                "changes": [
                    {"op": "append_guidance", "items": ["a"]},
                    {"op": "append_guidance", "items": ["b"]},
                ]
            },
        )
    with pytest.raises(MaterializeError):
        materialize(
            BASELINE, MEMBER, {"changes": [{"op": "set_description", "value": "x", "extra": 1}]}
        )
    with pytest.raises(MaterializeError) as excinfo:
        materialize(
            b"---\nname: demo\ndescription: x\n---\n" + b"a" * 66000,
            MEMBER,
            {"changes": [{"op": "append_guidance", "items": ["x" * 200, "y" * 200]}]},
        )
    assert excinfo.value.code == "INVALID_TARGET"


def test_baseline_uses_only_target_corrections_dedupes_and_reports_skips() -> None:
    target = TargetRef("ver_1", "sha256:" + "1" * 64, MEMBER)
    units = [
        {
            "kind": "user_correction",
            "target_member": MEMBER,
            "payload": {"correction_seq": seq, "correction_text": text},
        }
        for seq, text in enumerate(
            [
                "  以后先给结论  ",
                "以后先给结论",
                "x" * 201,
                "不要省略步骤",
                "第三条",
                "第四条",
                "第五条",
                "第六条",
            ],
            start=1,
        )
    ]
    result = generate_baseline(target, units)
    assert len(result.proposals) == 1
    proposal = result.proposals[0]
    assert proposal["generator"] == "deterministic.v1"
    assert proposal["evidence_seqs"] == [1, 4, 5, 6, 7]
    assert proposal["draft"]["changes"][0]["items"] == [
        "以后先给结论",
        "不要省略步骤",
        "第三条",
        "第四条",
        "第五条",
    ]
    assert "来自 5 条" in proposal["diagnosis"]
    assert "BASELINE_ITEM_SKIPPED:3" in result.warnings
    assert "BASELINE_ITEMS_OMITTED:1" in result.warnings
    empty = generate_baseline(target, [])
    assert empty.proposals == ()
    assert empty.warnings == ("NO_USABLE_UNIT",)
