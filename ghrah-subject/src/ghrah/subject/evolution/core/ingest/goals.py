# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""会话目标识别与无关剔除。

P0 由 ``GoalJudge`` 端口提供；本模块只做三件事：
1. 空会话直接判 ``no_task``，不调用模型；
2. 把 P0 输出映射为 ``included`` / ``excluded`` / ``needs_review``；
3. 写 ``goal.json`` 与 ``relevance.jsonl`` / ``excluded.jsonl`` / ``goal_report.json``。

只有 ``relevant=false`` 且 ``confidence=high`` 才允许剔除；其余不确定结果一律
进 ``needs_review``，不删除轨迹。剔除率超过阈值只把报告标为 ``manual_review``，
不擅自继续训练。
"""

from __future__ import annotations

import json
import logging
import os
import tempfile
from pathlib import Path
from typing import Any

from ghrah.subject.evolution.core.domain.errors import (
    GoalDecisionError,
    GoalJudgeError,
    PackageWriteError,
)
from ghrah.subject.evolution.core.domain.models import (
    GoalDecision,
    GoalFilterReport,
    GoalRecord,
    SessionTrajectory,
)
from ghrah.subject.evolution.core.domain.ports import GoalJudge
from ghrah.subject.evolution.core.progress import progress

logger = logging.getLogger(__name__)

_FILTER_STATUS_ZH = {
    "included": "纳入",
    "excluded": "排除",
    "needs_review": "待复核",
}
_CONFIDENCE_ZH = {"high": "高", "medium": "中", "low": "低"}


def _display(value: object, labels: dict[str, str]) -> str:
    """日志里同时保留中文含义和原始枚举，方便人读也方便对照报告。"""
    text = str(value)
    return f"{labels[text]}({text})" if text in labels else text


__all__ = ["EXCLUDE_RATIO_THRESHOLD", "identify_goals"]

EXCLUDE_RATIO_THRESHOLD = 0.8
"""剔除率告警阈值；超过即转人工复核，不自动继续。"""


def _has_user(trajectory: SessionTrajectory) -> bool:
    return any(line.role == "user" for line in trajectory.transcript)


def _empty_decision() -> GoalDecision:
    return GoalDecision(
        relevant=False,
        main_goal="",
        task_type="other",
        confidence="high",
        reason="no_task",
        evidence_turns=(),
        rationale="会话没有用户轮次",
        model=None,
        prompt_version="static",
    )


def _fallback_decision(exc: Exception) -> GoalDecision:
    detail = str(exc).strip()
    rationale = f"P0 失败: {detail}"[:200] if detail else "P0 失败"
    return GoalDecision(
        relevant=False,
        main_goal="",
        task_type="other",
        confidence="low",
        reason="other",
        evidence_turns=(),
        rationale=rationale,
        model=None,
        prompt_version="unknown",
    )


def _decide(trajectory: SessionTrajectory, judge: GoalJudge) -> GoalDecision:
    if not _has_user(trajectory):
        return _empty_decision()
    try:
        return judge.judge(trajectory)
    except (GoalJudgeError, GoalDecisionError) as exc:
        return _fallback_decision(exc)


def _filter_status(decision: GoalDecision) -> str:
    if decision.relevant:
        return "included" if decision.main_goal.strip() else "needs_review"
    if decision.confidence == "high" and decision.reason is not None:
        return "excluded"
    return "needs_review"


def _goal_payload(record: GoalRecord) -> dict[str, Any]:
    decision = record.decision
    return {
        "relevant": decision.relevant,
        "main_goal": decision.main_goal,
        "task_type": decision.task_type,
        "confidence": decision.confidence,
        "reason": decision.reason,
        "evidence_turns": list(decision.evidence_turns),
        "filter_status": record.filter_status,
        "model": decision.model,
        "prompt_version": decision.prompt_version,
        "rationale": decision.rationale,
    }


def _write_json(path: Path, value: Any) -> None:
    text = json.dumps(value, ensure_ascii=False, indent=2, sort_keys=False) + "\n"
    with path.open("w", encoding="utf-8", newline="\n") as handle:
        handle.write(text)


def _write_goal(trajectory_root: Path, record: GoalRecord) -> None:
    directory = trajectory_root / record.trajectory.traj_id
    if not directory.is_dir():
        raise PackageWriteError(f"轨迹目录不存在: {directory}")
    path = directory / "goal.json"
    handle, temp_name = tempfile.mkstemp(prefix=".goal.", suffix=".tmp", dir=directory)
    os.close(handle)
    temp = Path(temp_name)
    try:
        _write_json(temp, _goal_payload(record))
        os.replace(temp, path)
    except OSError as exc:
        temp.unlink(missing_ok=True)
        raise PackageWriteError(f"写出 goal.json 失败: {path}") from exc


def _write_jsonl(path: Path, records: tuple[GoalRecord, ...]) -> None:
    with path.open("w", encoding="utf-8", newline="\n") as handle:
        for record in records:
            payload = {
                "traj_id": record.trajectory.traj_id,
                "session_id": record.trajectory.session_id,
                **_goal_payload(record),
            }
            handle.write(json.dumps(payload, ensure_ascii=False) + "\n")


def _write_audit(report: GoalFilterReport, audit_root: Path) -> None:
    audit_root.mkdir(parents=True, exist_ok=True)
    excluded = report.excluded
    models = sorted({record.decision.model for record in report.records if record.decision.model})
    prompt_versions = sorted({record.decision.prompt_version for record in report.records})
    summary = {
        "total": report.total,
        "included": len(report.included),
        "excluded": len(excluded),
        "needs_review": len(report.needs_review),
        "excluded_ratio": report.excluded_ratio,
        "threshold": report.threshold,
        "status": report.status,
        "error_code": report.error_code,
        "models": models,
        "prompt_versions": prompt_versions,
    }
    try:
        _write_jsonl(audit_root / "relevance.jsonl", report.records)
        _write_jsonl(audit_root / "excluded.jsonl", excluded)
        _write_json(audit_root / "goal_report.json", summary)
    except OSError as exc:
        raise PackageWriteError(f"写出审计文件失败: {audit_root}") from exc


def identify_goals(
    trajectories: tuple[SessionTrajectory, ...] | list[SessionTrajectory],
    judge: GoalJudge,
    *,
    trajectory_root: str | Path | None = None,
    audit_root: str | Path | None = None,
    exclude_ratio_threshold: float = EXCLUDE_RATIO_THRESHOLD,
) -> GoalFilterReport:
    """对一批会话轨迹执行 P0 判定并写出审计。

    Args:
        trajectories: 轨迹重建产出的轨迹。
        judge: P0 端口；真实模型实现或 ``StaticGoalJudge``。
        trajectory_root: 轨迹包根目录；给定则把 ``goal.json`` 写回包内。
        audit_root: 审计目录；给定则写三个审计文件。
        exclude_ratio_threshold: 剔除率阈值，超过即标 ``manual_review``。

    Returns:
        ``GoalFilterReport``；``status`` 为 ``ok`` / ``manual_review`` / ``no_included``。

    Raises:
        GoalDecisionError: 阈值非法。
        PackageWriteError: ``goal.json`` 或审计文件写出失败。
    """
    if not 0.0 <= exclude_ratio_threshold <= 1.0:
        raise GoalDecisionError("exclude_ratio_threshold 必须在 [0, 1] 内")
    records: list[GoalRecord] = []
    total_trajectories = len(trajectories)
    trajectories_with_progress = progress(
        trajectories,
        desc="P0 目标判定",
        total=total_trajectories,
        unit="条轨迹",
    )
    for index, trajectory in enumerate(trajectories_with_progress, start=1):
        logger.info(
            "P0 目标判定 %s/%s 开始 轨迹=%s 会话=%s",
            index,
            total_trajectories,
            trajectory.traj_id,
            trajectory.session_id,
        )
        decision = _decide(trajectory, judge)
        record = GoalRecord(
            trajectory=trajectory,
            decision=decision,
            filter_status=_filter_status(decision),
        )
        logger.info(
            "P0 目标判定 %s/%s 完成 轨迹=%s 状态=%s 相关=%s 置信度=%s",
            index,
            total_trajectories,
            trajectory.traj_id,
            _display(record.filter_status, _FILTER_STATUS_ZH),
            "是" if decision.relevant else "否",
            _display(decision.confidence, _CONFIDENCE_ZH),
        )
        records.append(record)
        if trajectory_root is not None:
            _write_goal(Path(trajectory_root), record)

    total = len(records)
    excluded_count = sum(1 for record in records if record.filter_status == "excluded")
    included_count = sum(1 for record in records if record.filter_status == "included")
    excluded_ratio = round(excluded_count / total, 4) if total else 0.0
    if included_count == 0:
        status = "no_included"
        error_code = "E-CFG-002"
    elif excluded_ratio > exclude_ratio_threshold:
        status = "manual_review"
        error_code = "E-FILTER-001"
    else:
        status = "ok"
        error_code = None
    report = GoalFilterReport(
        records=tuple(records),
        excluded_ratio=excluded_ratio,
        threshold=exclude_ratio_threshold,
        status=status,
        error_code=error_code,
    )
    if audit_root is not None:
        _write_audit(report, Path(audit_root))
    return report
