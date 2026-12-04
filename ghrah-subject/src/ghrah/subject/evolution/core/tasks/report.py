# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""演化任务结束报告：问题、修改点、验证与版本落成。"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml

from ghrah.subject.evolution.core.domain.layout import TaskLayout

__all__ = ["build_task_report", "write_task_report"]


def _read_json(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except OSError, json.JSONDecodeError:
        return None
    return payload if isinstance(payload, dict) else None


def _read_yaml(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    try:
        payload = yaml.safe_load(path.read_text(encoding="utf-8"))
    except OSError, yaml.YAMLError:
        return None
    return payload if isinstance(payload, dict) else None


def _titles(value: Any, *, kind: str) -> list[dict[str, str]]:
    items: list[dict[str, str]] = []
    if isinstance(value, str) and value.strip():
        return [{"kind": kind, "title": value.strip()}]
    if not isinstance(value, list):
        return items
    for item in value:
        if isinstance(item, str) and item.strip():
            title = item.strip()
        elif isinstance(item, dict):
            title = str(
                item.get("title")
                or item.get("summary")
                or item.get("cause")
                or item.get("problem")
                or ""
            ).strip()
        else:
            title = ""
        if title:
            items.append({"kind": kind, "title": title})
    return items


def _collect_problems(layout: TaskLayout) -> tuple[list[dict[str, Any]], int]:
    problems: list[dict[str, Any]] = []
    records_count = 0
    if not layout.members.is_dir():
        return problems, records_count
    seen: set[str] = set()
    for member_dir in sorted(layout.members.iterdir()):
        if not member_dir.is_dir():
            continue
        payload = _read_json(member_dir / "records.json")
        if payload is None:
            continue
        records = payload.get("records")
        if not isinstance(records, list):
            continue
        records_count += len(records)
        for record in records:
            if not isinstance(record, dict):
                continue
            confidence = str((record.get("outcome") or {}).get("confidence") or "low")
            for key in ("failure_causes", "failure_memory"):
                for item in _titles(record.get(key), kind=key):
                    title = item["title"]
                    if title in seen:
                        continue
                    seen.add(title)
                    problems.append(
                        {
                            "member_key": member_dir.name,
                            "kind": item["kind"],
                            "title": title,
                            "confidence": confidence,
                            "record_id": record.get("record_id"),
                        }
                    )
    return problems[:100], records_count


def _collect_changes(layout: TaskLayout, delta: dict[str, Any]) -> list[dict[str, Any]]:
    changes: dict[str, dict[str, Any]] = {}
    raw_members = delta.get("member_changes")
    if isinstance(raw_members, list):
        for item in raw_members:
            if not isinstance(item, dict):
                continue
            key = str(item.get("member_key") or "")
            if not key:
                continue
            changes[key] = {
                "member_key": key,
                "files": int(item.get("files") or 0),
                "proposed": 0,
                "applied": 0,
                "rejected": 0,
                "patches": [],
            }
    if layout.members.is_dir():
        for member_dir in sorted(layout.members.iterdir()):
            if not member_dir.is_dir():
                continue
            payload = _read_json(member_dir / "patch" / "changes.json")
            if payload is None:
                continue
            entry = changes.setdefault(
                member_dir.name,
                {
                    "member_key": member_dir.name,
                    "files": 0,
                    "proposed": 0,
                    "applied": 0,
                    "rejected": 0,
                    "patches": [],
                },
            )
            entry["proposed"] = int(payload.get("proposed") or 0)
            entry["applied"] = len(payload.get("applied") or [])
            entry["rejected"] = len(payload.get("rejected") or [])
            entry["patches"] = [
                {"file": str(patch.get("file") or ""), "op": str(patch.get("op") or "")}
                for patch in (payload.get("applied") or [])
                if isinstance(patch, dict)
            ][:20]
    return [
        item for item in changes.values() if item["files"] or item["applied"] or item["proposed"]
    ]


def build_task_report(
    task_id: str,
    *,
    root: str | Path,
    mode: str,
    status: str,
    decision: str | None = None,
    adoption: dict[str, Any] | None = None,
    error: str | None = None,
) -> dict[str, Any]:
    """从任务目录汇总结束后可展示的报告。"""
    layout = TaskLayout(Path(root) / task_id)
    snapshot = _read_json(layout.task_json) or {}
    ability = snapshot.get("ability") if isinstance(snapshot.get("ability"), dict) else {}
    goal = _read_json(layout.goal_report) or {}
    participation = _read_json(layout.participation_json) or {}
    eval_split = _read_json(layout.eval_split_json) or {}
    delta = _read_yaml(layout.delta_yaml) or {}
    evaluation = _read_yaml(layout.evaluation_yaml) or {}
    if adoption is None:
        adoption = _read_json(layout.root / "adoption.json")
    if decision is None:
        decision = str(evaluation.get("decision") or "")

    problems, records_count = _collect_problems(layout)
    changes = _collect_changes(layout, delta)
    verification = evaluation.get("verification")
    if not isinstance(verification, dict):
        verification = {}

    candidate_version = str(delta.get("candidate_version") or evaluation.get("candidate") or "")
    base_version = str(delta.get("base_version") or ability.get("version") or "")
    version = {
        "base_version": base_version,
        "candidate_version": candidate_version,
        "candidate_digest": delta.get("candidate_digest") or "",
        "adopted": adoption is not None,
        "installed_version": str((adoption or {}).get("version") or ""),
        "installed_root": str((adoption or {}).get("root") or ""),
    }
    notices: list[str] = []
    if not problems:
        notices.append("未提取到明确的失败原因记录")
    if not changes:
        notices.append("没有产生成员修改")
    if mode == "ingest":
        notices.append("当前任务为 ingest 模式，只完成前半段分析")
    if decision == "manual_review":
        notices.append("评测为人工复核；自动落版本未执行")
    if error:
        notices.append(error)

    participating = participation.get("summary") if isinstance(participation, dict) else {}
    if not isinstance(participating, dict):
        participating = {}
    return {
        "task_id": task_id,
        "generated_at": datetime.now(UTC).isoformat(),
        "mode": mode,
        "status": status,
        "decision": decision,
        "ability": {
            "full_name": ability.get("full_name"),
            "version": ability.get("version"),
            "digest": ability.get("digest"),
        },
        "summary": {
            "trajectories": int(goal.get("total") or 0),
            "included": int(goal.get("included") or 0),
            "excluded": int(goal.get("excluded") or 0),
            "needs_review": int(goal.get("needs_review") or 0),
            "participating": int(participating.get("participating") or 0),
            "evolvable": int(participating.get("evolvable") or 0),
            "records": records_count,
            "changes": len(changes),
            "verification_ok": bool(verification.get("ok")),
            "eval_cases": len(evaluation.get("cases") or []),
            "eval_set": eval_split.get("set_id") or "",
        },
        "problems": problems,
        "changes": changes,
        "verification": {
            "ok": bool(verification.get("ok")),
            "checks": verification.get("checks") or [],
            "violations": verification.get("violations") or [],
        },
        "version": version,
        "notices": notices,
        "error": error,
    }


def write_task_report(
    task_id: str,
    *,
    root: str | Path,
    mode: str,
    status: str,
    decision: str | None = None,
    adoption: dict[str, Any] | None = None,
    error: str | None = None,
) -> dict[str, Any]:
    """生成并写 ``<task>/report.json``。"""
    report = build_task_report(
        task_id,
        root=root,
        mode=mode,
        status=status,
        decision=decision,
        adoption=adoption,
        error=error,
    )
    layout = TaskLayout(Path(root) / task_id)
    layout.root.mkdir(parents=True, exist_ok=True)
    (layout.root / "report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    return report
