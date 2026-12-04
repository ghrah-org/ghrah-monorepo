# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""M7 评测产物：无重放引擎时明确标记 not_replayable。"""

from __future__ import annotations

import json
from pathlib import Path

import yaml

from ghrah.subject.evolution.core import (
    TaskLayout,
    TaskRecord,
    TaskStore,
    decide_from_cases,
    evaluate_task,
)


def test_evaluate_writes_manual_review_without_replay(tmp_path: Path) -> None:
    out_root = tmp_path / "tasks"
    layout = TaskLayout(out_root / "task-1").ensure()
    layout.task_json.write_text(
        json.dumps(
            {
                "task_id": "task-1",
                "ability": {"full_name": "demo.pkg", "version": "1.2.3"},
                "label_snapshot": {"sha256": "sha256:labels"},
            }
        )
        + "\n",
        encoding="utf-8",
    )
    layout.eval_split_json.write_text(
        json.dumps(
            {
                "set_id": "eval-1",
                "sha256": "sha256:split",
                "group_by": "session_id",
                "label_basis_mix": {"verifier": 0, "attestation": 1, "rule": 0, "rubric": 0},
            }
        )
        + "\n",
        encoding="utf-8",
    )
    layout.candidate.mkdir()
    (layout.candidate / "ability.yaml").write_text(
        yaml.safe_dump(
            {
                "format": "ghrah.ability-definition",
                "schema_version": "2",
                "identity": {"namespace": "demo", "name": "pkg", "version": "1.2.4"},
                "members": [
                    {
                        "namespace": "demo",
                        "name": "pkg",
                        "member": "demo.pkg.demo-skill",
                        "type": "skill",
                        "data": {"path": "skills/demo-skill/SKILL.md"},
                    }
                ],
            },
            allow_unicode=True,
            sort_keys=False,
        ),
        encoding="utf-8",
    )
    skill_dir = layout.candidate / "skills" / "demo-skill"
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text("# demo\n", encoding="utf-8")
    with TaskStore(layout.task_db) as store:
        store.create_task(
            TaskRecord(
                task_id="task-1",
                ability_full_name="demo.pkg",
                base_version="1.2.3",
                base_digest="sha256:base",
                pool_sha256="sha256:pool",
                report_sha256="sha256:report",
                status="evaluating",
                created_at="2026-11-26T00:00:00+00:00",
            )
        )
    result = evaluate_task(
        "task-1",
        root=out_root,
        baseline_model="m1",
        used_model="m1",
    )
    assert result["decision"] == "manual_review"
    assert result["eval_set"]["not_replayable"] is True
    assert result["model_alignment"]["aligned"] is True
    payload = yaml.safe_load(layout.evaluation_yaml.read_text(encoding="utf-8"))
    assert payload["cases"] == []
    with TaskStore(layout.task_db) as store:
        assert store.get_task("task-1").status == "evaluating"


def test_evaluate_rejects_candidate_with_missing_member_file(tmp_path: Path) -> None:
    out_root = tmp_path / "tasks"
    layout = TaskLayout(out_root / "task-2").ensure()
    layout.task_json.write_text(
        json.dumps({"task_id": "task-2", "ability": {"full_name": "demo.pkg", "version": "1.2.3"}})
        + "\n",
        encoding="utf-8",
    )
    layout.eval_split_json.write_text(
        json.dumps({"set_id": "eval-1", "sha256": "sha256:split", "group_by": "session_id"}) + "\n",
        encoding="utf-8",
    )
    layout.candidate.mkdir()
    (layout.candidate / "ability.yaml").write_text(
        yaml.safe_dump(
            {
                "identity": {"namespace": "demo", "name": "pkg", "version": "1.2.4"},
                "members": [
                    {
                        "member": "demo.pkg.demo-skill",
                        "type": "skill",
                        "data": {"path": "skills/demo-skill/SKILL.md"},
                    }
                ],
            },
            allow_unicode=True,
            sort_keys=False,
        ),
        encoding="utf-8",
    )
    with TaskStore(layout.task_db) as store:
        store.create_task(
            TaskRecord(
                task_id="task-2",
                ability_full_name="demo.pkg",
                base_version="1.2.3",
                base_digest="sha256:base",
                pool_sha256="sha256:pool",
                report_sha256="sha256:report",
                status="evaluating",
                created_at="2026-11-26T00:00:00+00:00",
            )
        )
    result = evaluate_task("task-2", root=out_root)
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
