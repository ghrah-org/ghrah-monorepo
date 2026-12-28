# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""任务视图的纯组装助手：成员索引、报告构造与阶段状态映射。"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from ghrah_evolution.core.domain.models import TaskBundle
from ghrah_evolution.core.tasks.report import build_report_from_states
from ghrah_evolution.entity.constants import STAGE_ORDER
from ghrah_evolution.entity.results import (
    MemberAnalysisVO,
    MemberSubtaskVO,
    MemberSynthesisVO,
    MemberVO,
    StageStateVO,
)
from ghrah_evolution.entity.values import Scalar, object_value

__all__ = [
    "_DURATION",
    "_build_members",
    "_build_report",
    "_scalar",
    "_stage_states",
]


_DURATION = Callable[[str | None, str | None], int | None]


def _scalar(value: Any) -> Scalar:
    """把动态值收窄为 JSON 标量；非标量回落为 None。"""
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    return None


def _build_members(
    context: dict[str, Any],
    subtasks: tuple[Any, ...],
    analysis: dict[str, Any] | None,
    synthesis: dict[str, Any] | None,
) -> tuple[MemberVO, ...]:
    """把 context/subtasks/analysis/synthesis 的成员视图合并成页面索引。"""
    subtask_by_key = {item.member_key: item for item in subtasks}
    analysis_by_key = {
        str(item.get("member_key")): item
        for item in (analysis or {}).get("members", [])
        if isinstance(item, dict)
    }
    synthesis_by_key = {
        str(item.get("member_key")): item
        for item in (synthesis or {}).get("members", [])
        if isinstance(item, dict)
    }
    ordered: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in context.get("members", []):
        if not isinstance(item, dict):
            continue
        key = str(item.get("key") or "")
        if not key or key in seen:
            continue
        seen.add(key)
        ordered.append(item)
    for key in subtask_by_key:
        if key not in seen:
            seen.add(key)
            ordered.append({"key": key})

    members: list[MemberVO] = []
    for item in ordered:
        key = str(item.get("key"))
        subtask = subtask_by_key.get(key)
        analysis_item = analysis_by_key.get(key)
        synthesis_item = synthesis_by_key.get(key)
        records = (analysis_item or {}).get("records", [])
        rejected = (analysis_item or {}).get("rejected", [])
        changed_files = (synthesis_item or {}).get("changed_files", {})
        members.append(
            MemberVO(
                key=key,
                type=str(
                    item.get("type") or (subtask.member_type if subtask is not None else "") or ""
                ),
                member_sha256=_scalar(
                    item.get("member_sha256")
                    or item.get("sha256")
                    or (subtask.member_sha256 if subtask is not None else None)
                ),
                subtask=(
                    MemberSubtaskVO(
                        status=subtask.status,
                        attempts=subtask.attempts,
                        last_error=subtask.last_error,
                        updated_at=subtask.updated_at,
                    )
                    if subtask is not None
                    else None
                ),
                analysis=(
                    MemberAnalysisVO(
                        status=_scalar(analysis_item.get("status")),
                        records=len(records) if isinstance(records, list) else 0,
                        rejected=len(rejected) if isinstance(rejected, list) else 0,
                    )
                    if analysis_item is not None
                    else None
                ),
                synthesis=(
                    MemberSynthesisVO(
                        status=_scalar(synthesis_item.get("status")),
                        patches=len(synthesis_item.get("applied") or []),
                        changed_files=len(changed_files) if isinstance(changed_files, dict) else 0,
                    )
                    if synthesis_item is not None
                    else None
                ),
            )
        )
    return tuple(members)


def _build_report(
    task: Any,
    *,
    context: dict[str, Any],
    ingest: Any,
    analysis: Any,
    synthesis: Any,
    aggregate: Any,
    evaluation: Any,
    adoption: Any,
    mode: str,
    decision: Any,
    **extra: Any,
) -> Any:
    """构造报告；输入不符合报告契约时返回 None（沿用既有行为）。"""
    try:
        return build_report_from_states(
            task.task_id,
            context=context,
            ingest=ingest,
            analysis=analysis,
            synthesis=synthesis,
            aggregate=aggregate,
            evaluation=evaluation,
            adoption=adoption,
            mode=mode,
            status=task.status,
            decision=decision,
            error=task.error_detail,
            **extra,
        )
    except ValueError, TypeError:
        return None


def _stage_states(bundle: TaskBundle) -> tuple[dict[str, StageStateVO], tuple[str, ...]]:
    """把阶段记录转成 VO 映射与按规范顺序排列的已存在阶段名。"""
    by_name: dict[str, StageStateVO] = {}
    for item in bundle.states:
        by_name[item.stage] = StageStateVO(
            stage=item.stage,
            status=item.status,
            revision=item.revision,
            schema_version=item.schema_version,
            payload_sha256=item.payload_sha256,
            created_at=item.created_at,
            updated_at=item.updated_at,
            payload_bytes=item.payload_bytes,
            payload=object_value(item.payload),
        )
    ordered = tuple(name for name in STAGE_ORDER if name in by_name)
    ordered += tuple(name for name in by_name if name not in STAGE_ORDER)
    return by_name, ordered
