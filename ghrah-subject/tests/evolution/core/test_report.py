# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""任务结束报告的纯内存汇总测试。"""

from __future__ import annotations

from ghrah.subject.evolution.core.tasks.report import build_report_from_states


def test_build_report_from_states_collects_problems_changes_and_version() -> None:
    report = build_report_from_states(
        "t1",
        context={
            "ability": {
                "full_name": "demo.cutter",
                "version": "0.1.0",
                "digest": "sha256:base",
            }
        },
        ingest={
            "goal_report": {"total": 3, "included_count": 2, "excluded_count": 1},
            "participation": {"summary": {"participating": 2, "evolvable": 1}},
            "eval_split": {"set_id": "eval-1"},
        },
        analysis={
            "members": [
                {
                    "member_key": "demo-skill",
                    "records": [
                        {
                            "record_id": "r1",
                            "label": {"status": "fail", "confidence": "high"},
                            "failure_causes": [{"title": "缺少参数校验"}],
                        }
                    ],
                }
            ]
        },
        synthesis={
            "members": [
                {
                    "member_key": "demo-skill",
                    "changed_files": {"SKILL.md": "# Demo\n"},
                    "proposed": 1,
                    "applied": [{"file": "SKILL.md", "op": "replace"}],
                    "rejected": [],
                }
            ]
        },
        aggregate={
            "ability": {
                "base_version": "0.1.0",
                "new_version": "0.1.1",
                "package_digest": "sha256:candidate",
            }
        },
        evaluation={
            "decision": "adopt",
            "verification": {"ok": True, "checks": [{"id": "manifest"}], "violations": []},
            "cases": [{"traj_id": "eval-1", "ok": True}],
        },
        adoption={"version": "0.1.1", "root": "/tmp/installed"},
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
