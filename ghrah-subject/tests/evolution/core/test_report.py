# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""任务结束报告的纯文件汇总测试。"""

from __future__ import annotations

import json
from pathlib import Path

import yaml

from ghrah.subject.evolution.core.tasks.report import build_task_report


def test_build_task_report_collects_problems_changes_and_version(tmp_path: Path) -> None:
    task_root = tmp_path / "tasks" / "t1"
    (task_root / "ingest" / "outcomes").mkdir(parents=True)
    (task_root / "members" / "demo-skill" / "patch").mkdir(parents=True)
    (task_root / "task.json").write_text(
        json.dumps(
            {
                "ability": {
                    "full_name": "demo.cutter",
                    "version": "0.1.0",
                    "digest": "sha256:base",
                }
            }
        ),
        encoding="utf-8",
    )
    (task_root / "ingest" / "goal_report.json").write_text(
        json.dumps({"total": 3, "included": 2, "excluded": 1, "needs_review": 0}),
        encoding="utf-8",
    )
    (task_root / "ingest" / "participation.json").write_text(
        json.dumps({"summary": {"participating": 2, "evolvable": 1}}),
        encoding="utf-8",
    )
    (task_root / "members" / "demo-skill" / "records.json").write_text(
        json.dumps(
            {
                "records": [
                    {
                        "record_id": "r1",
                        "outcome": {"confidence": "high"},
                        "failure_causes": [{"title": "缺少参数校验"}],
                    }
                ]
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (task_root / "members" / "demo-skill" / "patch" / "changes.json").write_text(
        json.dumps(
            {
                "proposed": 1,
                "applied": [{"file": "SKILL.md", "op": "replace"}],
                "rejected": [],
            }
        ),
        encoding="utf-8",
    )
    (task_root / "delta.yaml").write_text(
        yaml.safe_dump(
            {
                "base_version": "0.1.0",
                "candidate_version": "0.1.1",
                "candidate_digest": "sha256:candidate",
                "member_changes": [{"member_key": "demo-skill", "files": 1}],
            },
            allow_unicode=True,
        ),
        encoding="utf-8",
    )
    (task_root / "evaluation.yaml").write_text(
        yaml.safe_dump(
            {
                "decision": "adopt",
                "candidate": "0.1.1",
                "verification": {"ok": True, "checks": [{"id": "manifest"}], "violations": []},
            },
            allow_unicode=True,
        ),
        encoding="utf-8",
    )
    (task_root / "adoption.json").write_text(
        json.dumps({"version": "0.1.1", "root": str(tmp_path / "installed")}),
        encoding="utf-8",
    )

    report = build_task_report(
        "t1",
        root=tmp_path / "tasks",
        mode="full",
        status="done",
        decision="adopt",
    )
    assert report["summary"]["trajectories"] == 3
    assert report["summary"]["changes"] == 1
    assert report["problems"] == [
        {
            "member_key": "demo-skill",
            "kind": "failure_causes",
            "title": "缺少参数校验",
            "confidence": "high",
            "record_id": "r1",
        }
    ]
    assert report["changes"][0]["applied"] == 1
    assert report["verification"]["ok"] is True
    assert report["version"]["candidate_version"] == "0.1.1"
    assert report["version"]["adopted"] is True
    assert report["version"]["installed_version"] == "0.1.1"
