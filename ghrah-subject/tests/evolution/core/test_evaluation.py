# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""M7 评测阶段：临时包校验；无重放引擎时明确标记 not_replayable。"""

from __future__ import annotations

import shutil
from pathlib import Path

from ghrah.subject.evolution.core import decide_from_cases, evaluate_package
from ghrah.subject.evolution.core.release.versioning import create_ability_version

BASE_MANIFEST = (
    "format: ghrah.ability-definition\n"
    "schema_version: '2'\n"
    "identity:\n"
    "  namespace: demo\n"
    "  name: pkg\n"
    "  version: 1.2.3\n"
    "title: Demo\n"
    "description: Demo package.\n"
    "members: []\n"
)


def _base(tmp_path: Path) -> Path:
    root = tmp_path / "base"
    (root / "skills" / "demo-skill").mkdir(parents=True)
    (root / "ability.yaml").write_text(BASE_MANIFEST, encoding="utf-8", newline="\n")
    (root / "skills" / "demo-skill" / "SKILL.md").write_text(
        "---\nname: demo-skill\ndescription: Demo skill.\n---\n\n# demo\n",
        encoding="utf-8",
        newline="\n",
    )
    return root


def _context(base: Path) -> dict[str, object]:
    return {
        "ability": {
            "full_name": "demo.pkg",
            "version": "1.2.3",
            "digest": "sha256:base",
            "package_root": str(base),
        },
        "label_snapshot": {"sha256": "sha256:labels"},
        "pool": {"refs": []},
    }


def _ingest() -> dict[str, object]:
    return {
        "eval_split": {
            "set_id": "eval-1",
            "sha256": "sha256:split",
            "group_by": "session_id",
            "eval_ids": [],
            "label_basis_mix": {"verifier": 0, "attestation": 1, "rule": 0, "rubric": 0},
        }
    }


def test_evaluate_package_returns_manual_review_without_replay(tmp_path: Path) -> None:
    base = _base(tmp_path)
    candidate = tmp_path / "candidate"
    create_ability_version(base, candidate, file_updates={})
    result = evaluate_package(
        "task-1",
        context=_context(base),
        ingest=_ingest(),
        labels={},
        package_root=candidate,
        baseline_model="m1",
        used_model="m1",
    )
    assert result["decision"] == "manual_review"
    assert result["eval_set"]["not_replayable"] is True
    assert result["model_alignment"]["aligned"] is True
    assert result["cases"] == []
    assert result["verification"]["ok"] is True


def test_evaluate_package_rejects_missing_member_file(tmp_path: Path) -> None:
    base = _base(tmp_path)
    candidate = tmp_path / "candidate"
    create_ability_version(base, candidate, file_updates={})
    shutil.rmtree(candidate / "skills" / "demo-skill")
    result = evaluate_package(
        "task-2",
        context=_context(base),
        ingest=_ingest(),
        labels={},
        package_root=candidate,
    )
    assert result["decision"] == "reject"
    assert result["verification"]["ok"] is False


def test_decide_from_cases_rejects_regression() -> None:
    decision = decide_from_cases(
        [
            {
                "baseline_ok": True,
                "candidate_ok": False,
                "steps": {"s1": 5, "s0": 3},
            }
        ]
    )
    assert decision["decision"] == "reject"
    assert decision["regression_count"] == 1


def test_decide_from_cases_adopts_fix() -> None:
    decision = decide_from_cases(
        [
            {
                "baseline_ok": False,
                "candidate_ok": True,
                "steps": {"s1": 2, "s0": 4},
            }
        ]
    )
    assert decision["decision"] == "adopt"
    assert decision["fixed_count"] == 1
    assert decision["step_delta_median"] == -2


def test_decide_from_cases_manual_review_when_no_change() -> None:
    decision = decide_from_cases(
        [
            {
                "baseline_ok": True,
                "candidate_ok": True,
                "steps": {"s1": 3, "s0": 3},
            }
        ]
    )
    assert decision["decision"] == "manual_review"
