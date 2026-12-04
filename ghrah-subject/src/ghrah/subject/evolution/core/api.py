# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""能力自进化的公开 Python API。

对外只暴露函数，不暴露连接、sqlite 行或内部 builder。CLI、HTTP 与任务编排层
都应调用这里的函数，而不是重新实现会话读取或轨迹重建。
"""

from __future__ import annotations

from pathlib import Path

from ghrah.subject.evolution.core.domain.models import (
    GoalFilterReport,
    OutcomeRecord,
    SessionRef,
    SessionTrajectory,
    SourceInfo,
)
from ghrah.subject.evolution.core.domain.ports import GoalJudge
from ghrah.subject.evolution.core.ingest.goals import identify_goals as _identify_goals
from ghrah.subject.evolution.core.ingest.outcomes import derive_outcomes as _derive_outcomes
from ghrah.subject.evolution.core.source.sqlite import SqliteSessionSource
from ghrah.subject.evolution.core.source.trajectory import normalize_session as _normalize_session
from ghrah.subject.evolution.core.source.trajectory import write_trajectory_package

__all__ = [
    "derive_outcomes",
    "identify_goals",
    "inspect_source",
    "list_sessions",
    "normalize_session",
    "normalize_sessions",
    "write_trajectory_package",
]


def inspect_source(path: str | Path) -> SourceInfo:
    """只读检查会话库的 schema 版本与行数。"""
    with SqliteSessionSource.open(path) as source:
        return source.info()


def list_sessions(
    path: str | Path,
    *,
    agent_ids: tuple[str, ...] | None = None,
    session_ids: tuple[str, ...] | None = None,
    since: str | None = None,
    until: str | None = None,
) -> list[SessionRef]:
    """列出会话（含分支），供任务创建或人工检查使用。"""
    with SqliteSessionSource.open(path) as source:
        return source.list_sessions(
            agent_ids=agent_ids,
            session_ids=session_ids,
            since=since,
            until=until,
        )


def normalize_session(
    path: str | Path,
    session_id: str,
    *,
    branch_id: str | None = None,
    output_root: str | Path | None = None,
) -> SessionTrajectory:
    """把一个 session 分支重建为轨迹；给定 ``output_root`` 时同时落盘。

    Args:
        path: 会话库路径。
        session_id: 会话标识。
        branch_id: 可选分支；缺省 active_branch_id，再缺省第一个。
        output_root: 轨迹包根目录；``None`` 时只返回内存对象。

    Returns:
        ``SessionTrajectory``。

    Raises:
        SourceError: 会话库不可读或 schema 不符。
        SessionNotFoundError: 会话不存在。
        BranchNotFoundError: 指定分支不存在。
        TrajectoryError: 轨迹无法重建。
        PackageWriteError: 轨迹包写出失败。
    """
    with SqliteSessionSource.open(path) as source:
        trajectory = _normalize_session(source, session_id, branch_id=branch_id)
    if output_root is not None:
        write_trajectory_package(trajectory, output_root)
    return trajectory


def normalize_sessions(
    path: str | Path,
    *,
    agent_ids: tuple[str, ...] | None = None,
    session_ids: tuple[str, ...] | None = None,
    since: str | None = None,
    until: str | None = None,
    output_root: str | Path | None = None,
) -> list[SessionTrajectory]:
    """批量重建会话轨迹；每条会话取自己的活动分支。

    单个会话失败时立即抛异常，由调用方决定跳过或终止；最小实现不静默吞错。
    """
    result: list[SessionTrajectory] = []
    with SqliteSessionSource.open(path) as source:
        sessions = source.list_sessions(
            agent_ids=agent_ids,
            session_ids=session_ids,
            since=since,
            until=until,
        )
        for session in sessions:
            trajectory = _normalize_session(source, session.session_id)
            if output_root is not None:
                write_trajectory_package(trajectory, output_root)
            result.append(trajectory)
    return result


def identify_goals(
    trajectories: tuple[SessionTrajectory, ...] | list[SessionTrajectory],
    judge: GoalJudge,
    *,
    trajectory_root: str | Path | None = None,
    audit_root: str | Path | None = None,
    exclude_ratio_threshold: float = 0.8,
) -> GoalFilterReport:
    """执行目标识别：P0 判定、`goal.json` 与 excluded 审计。

    Args:
        trajectories: 轨迹重建产出的会话轨迹。
        judge: P0 端口；真实模型适配器或确定性替身。
        trajectory_root: 轨迹包根目录；给定则写回 `goal.json`。
        audit_root: 审计目录；给定则写 `relevance.jsonl`、`excluded.jsonl` 与
            `goal_report.json`。
        exclude_ratio_threshold: 剔除率阈值，超过即标 `manual_review`。

    Returns:
        `GoalFilterReport`。
    """
    return _identify_goals(
        trajectories,
        judge,
        trajectory_root=trajectory_root,
        audit_root=audit_root,
        exclude_ratio_threshold=exclude_ratio_threshold,
    )


def derive_outcomes(
    report: GoalFilterReport,
    *,
    outcome_root: str | Path | None = None,
) -> tuple[OutcomeRecord, ...]:
    """对 `included` 轨迹派生会话级 outcome。

    Args:
        report: `identify_goals` 的结果。
        outcome_root: 结论目录；给定则写 `<traj_id>.json`。

    Returns:
        `OutcomeRecord` 元组；`excluded` 与 `needs_review` 不产生结论。
    """
    return _derive_outcomes(report, outcome_root=outcome_root)
