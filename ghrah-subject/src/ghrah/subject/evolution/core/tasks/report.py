# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""演化任务结束报告：从阶段状态汇总问题、修改点、验证与版本落成。"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Any

__all__ = ["build_report_from_states"]


def _titles(value: Any, *, kind: str) -> list[dict[str, str]]:
    items: list[dict[str, str]] = []
    if isinstance(value, str) and value.strip():
        return [{"kind": kind, "title": value.strip()}]
    if not isinstance(value, list):
        return items
    for item in value:
        if isinstance(item, str) and item.strip():
            title = item.strip()
        elif isinstance(item, Mapping):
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


def _collect_problems(
    analysis: Mapping[str, Any] | None,
) -> tuple[list[dict[str, Any]], int]:
    problems: list[dict[str, Any]] = []
    records_count = 0
    if not analysis:
        return problems, records_count
    seen: set[str] = set()
    for member in analysis.get("members", []):
        if not isinstance(member, Mapping):
            continue
        records = member.get("records")
        if not isinstance(records, list):
            continue
        records_count += len(records)
        member_key = str(member.get("member_key") or "")
        for record in records:
            if not isinstance(record, Mapping):
                continue
            label = record.get("label") or record.get("outcome") or {}
            confidence = str(
                (label.get("confidence") if isinstance(label, Mapping) else None) or "low"
            )
            for key in ("failure_causes", "failure_memory"):
                for item in _titles(record.get(key), kind=key):
                    title = item["title"]
                    if title in seen:
                        continue
                    seen.add(title)
                    problems.append(
                        {
                            "member_key": member_key,
                            "kind": item["kind"],
                            "title": title,
                            "confidence": confidence,
                            "record_id": record.get("record_id"),
                        }
                    )
    return problems[:100], records_count


def _collect_changes(synthesis: Mapping[str, Any] | None) -> list[dict[str, Any]]:
    changes: list[dict[str, Any]] = []
    if not synthesis:
        return changes
    for member in synthesis.get("members", []):
        if not isinstance(member, Mapping):
            continue
        changed_files = member.get("changed_files")
        files = changed_files if isinstance(changed_files, Mapping) else {}
        applied = member.get("applied")
        applied_items = applied if isinstance(applied, list) else []
        rejected = member.get("rejected")
        rejected_items = rejected if isinstance(rejected, list) else []
        if not files and not applied_items and not rejected_items:
            continue
        changes.append(
            {
                "member_key": str(member.get("member_key") or ""),
                "files": len(files),
                "proposed": int(member.get("proposed") or 0),
                "applied": len(applied_items),
                "rejected": len(rejected_items),
                "patches": [
                    {
                        "file": str(item.get("file") or ""),
                        "op": str(item.get("op") or ""),
                    }
                    for item in applied_items[:20]
                    if isinstance(item, Mapping)
                ],
            }
        )
    return changes


def _as_mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _as_sequence(value: Any) -> Sequence[Any]:
    return value if isinstance(value, Sequence) and not isinstance(value, (str, bytes)) else []


def build_report_from_states(
    task_id: str,
    *,
    context: Mapping[str, Any],
    ingest: Mapping[str, Any] | None,
    analysis: Mapping[str, Any] | None,
    synthesis: Mapping[str, Any] | None,
    aggregate: Mapping[str, Any] | None,
    evaluation: Mapping[str, Any] | None,
    adoption: Mapping[str, Any] | None = None,
    mode: str = "full",
    status: str = "done",
    decision: str | None = None,
    error: str | None = None,
    generated_at: str | None = None,
) -> dict[str, Any]:
    """从内存阶段对象生成 ``report.json`` 等价报告，不读写任务目录。"""
    ability = _as_mapping(context.get("ability"))
    ingest_payload = _as_mapping(ingest)
    goal_report = _as_mapping(ingest_payload.get("goal_report"))
    participation = _as_mapping(ingest_payload.get("participation"))
    eval_split = _as_mapping(ingest_payload.get("eval_split"))
    evaluation_payload = _as_mapping(evaluation)
    aggregate_payload = _as_mapping(aggregate)
    release_ability = _as_mapping(aggregate_payload.get("ability"))
    if decision is None:
        decision = str(evaluation_payload.get("decision") or "")
    problems, records_count = _collect_problems(analysis)
    changes = _collect_changes(synthesis)
    verification = _as_mapping(evaluation_payload.get("verification"))
    participating = _as_mapping(participation.get("summary"))
    base_version = str(release_ability.get("base_version") or ability.get("version") or "")
    candidate_version = str(
        release_ability.get("new_version") or evaluation_payload.get("candidate") or ""
    )
    adopted = adoption is not None
    version = {
        "base_version": base_version,
        "candidate_version": candidate_version,
        "candidate_digest": str(release_ability.get("package_digest") or ""),
        "adopted": adopted,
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
    return {
        "task_id": task_id,
        "generated_at": generated_at or datetime.now(UTC).isoformat(),
        "mode": mode,
        "status": status,
        "decision": decision,
        "ability": {
            "full_name": ability.get("full_name"),
            "version": ability.get("version"),
            "digest": ability.get("digest"),
        },
        "summary": {
            "trajectories": int(goal_report.get("total") or 0),
            "included": int(goal_report.get("included_count") or 0),
            "excluded": int(goal_report.get("excluded_count") or 0),
            "needs_review": int(goal_report.get("needs_review_count") or 0),
            "participating": int(participating.get("participating") or 0),
            "evolvable": int(participating.get("evolvable") or 0),
            "records": records_count,
            "changes": len(changes),
            "verification_ok": bool(verification.get("ok")),
            "eval_cases": len(_as_sequence(evaluation_payload.get("cases"))),
            "eval_set": eval_split.get("set_id") or "",
        },
        "problems": problems,
        "changes": changes,
        "verification": {
            "ok": bool(verification.get("ok")),
            "checks": list(_as_sequence(verification.get("checks"))),
            "violations": list(_as_sequence(verification.get("violations"))),
        },
        "version": version,
        "notices": notices,
        "error": error,
    }
