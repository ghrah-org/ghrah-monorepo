# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""S1 锚点补丁与拒绝留痕测试。"""

from __future__ import annotations

import pytest

from ghrah.subject.evolution.core import (
    Patch,
    PatchError,
    StaticPatchJudge,
    apply_patch,
    apply_patches,
)
from ghrah.subject.evolution.core.patches.synthesis import load_member_files, run_synthesis_stage


def _files() -> dict[str, str]:
    return {"SKILL.md": "# Demo\n\n## Steps\n\n- old\n"}


def test_load_member_files_skips_binary_assets(tmp_path) -> None:
    skill = tmp_path / "skills" / "demo"
    (skill / "assets").mkdir(parents=True)
    (skill / "SKILL.md").write_text("# Demo\n", encoding="utf-8")
    (skill / "assets" / "drawing.dxf").write_bytes(b"\x00\x01\x02")
    files = load_member_files(skill)
    assert "SKILL.md" in files
    assert "assets/drawing.dxf" not in files


def test_replace_requires_unique_anchor() -> None:
    updated = apply_patch(
        _files(),
        Patch(file="SKILL.md", op="replace", before="- old", after="- new"),
    )
    assert "- new" in updated["SKILL.md"]
    assert "- old" not in updated["SKILL.md"]


def test_duplicate_anchor_is_rejected() -> None:
    with pytest.raises(PatchError):
        apply_patch(
            {"SKILL.md": "x\nx\n"},
            Patch(file="SKILL.md", op="replace", before="x", after="y"),
        )


def test_insert_before_and_after() -> None:
    files = apply_patch(
        _files(),
        Patch(file="SKILL.md", op="insert_before", before="- old", after="- prep\n"),
    )
    assert "- prep\n- old" in files["SKILL.md"]
    files = apply_patch(
        files,
        Patch(file="SKILL.md", op="insert_after", before="- old", after="\n- post"),
    )
    assert "- old\n- post" in files["SKILL.md"]


def test_create_only_references_and_no_traversal() -> None:
    files = apply_patch(
        _files(),
        Patch(file="references/check.md", op="create", before=None, after="# Check\n"),
    )
    assert "references/check.md" in files
    with pytest.raises(PatchError):
        apply_patch(
            _files(),
            Patch(file="SKILL.md", op="create", before=None, after="x"),
        )
    with pytest.raises(PatchError):
        apply_patch(
            _files(),
            Patch(file="../outside.md", op="create", before=None, after="x"),
        )


def test_apply_patches_keeps_good_and_rejects_bad() -> None:
    updated, applied, rejected = apply_patches(
        _files(),
        [
            Patch(file="SKILL.md", op="replace", before="- old", after="- new"),
            Patch(file="SKILL.md", op="replace", before="missing", after="x"),
        ],
    )
    assert "- new" in updated["SKILL.md"]
    assert len(applied) == 1
    assert len(rejected) == 1
    assert "锚点" in rejected[0]["reason"]


def test_synthesize_member_with_static_judge_is_no_patch() -> None:
    result = run_synthesis_stage(
        "demo_skill",
        [],
        task_id="task-1",
        base_files=_files(),
        member_text="# Demo",
        judge=StaticPatchJudge(),
    )
    assert result["proposed"] == 0
    assert result["patch_changes"] == 0
    assert result["changed_files"] == {}


def test_synthesize_member_applies_patch() -> None:
    class Judge:
        def propose(self, member_key, member_text, records, cluster=None):
            return (Patch(file="SKILL.md", op="replace", before="- old", after="- new"),)

    record = {
        "record_id": "traj-1__demo_skill",
        "member_key": "demo_skill",
        "success_memory": [{"title": "补充步骤"}],
    }
    result = run_synthesis_stage(
        "demo_skill",
        [record],
        task_id="task-1",
        base_files=_files(),
        member_text="# Demo",
        judge=Judge(),
    )
    assert result["patch_changes"] == 1
    assert "- new" in result["changed_files"]["SKILL.md"]
