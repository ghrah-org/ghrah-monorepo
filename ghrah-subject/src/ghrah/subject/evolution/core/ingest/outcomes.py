# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""会话级 outcome 的确定性规则。

只消费轨迹重建的 ``signals`` 与 ``segments[].feedback``，不调用模型。
T1 验收器与 T4 评判尚未接入；当前实现覆盖 T2/T3，无证据即 ``unknown``。
"""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any

from ghrah.subject.evolution.core.domain.models import (
    GoalFilterReport,
    Outcome,
    OutcomeRecord,
    Segment,
    SessionTrajectory,
)

__all__ = ["derive_outcome", "derive_outcomes"]

_NEGATIVE_RELATIONS = frozenset({"retry", "correction"})


def _feedback(
    segments: tuple[Segment, ...],
    *,
    confidence: str,
    negative: bool,
) -> list[Segment]:
    result: list[Segment] = []
    for segment in segments:
        feedback = segment.feedback
        if not isinstance(feedback, dict):
            continue
        relation = feedback.get("relation")
        if feedback.get("confidence") != confidence:
            continue
        if negative and relation in _NEGATIVE_RELATIONS:
            result.append(segment)
        if not negative and relation == "acceptance":
            result.append(segment)
    return result


def _evidence(kind: str, ref: str, turn: int | None = None) -> dict[str, Any]:
    item: dict[str, Any] = {"kind": kind, "ref": ref}
    if turn is not None:
        item["turn"] = turn
    return item


def derive_outcome(trajectory: SessionTrajectory) -> Outcome:
    """按规则表派生一条会话的 outcome。

    冲突优先：显式正负证据同时出现时返回 ``unknown`` + ``conflict=true``，
    不按顺序强行取一方。
    """
    signals = trajectory.signals
    positive = bool(signals.get("explicit_positive"))
    negative = bool(signals.get("explicit_negative"))
    downstream = signals.get("downstream_ok")
    adopted = signals.get("adopted_hint")
    rework = int(signals.get("rework_count") or 0)
    high_negative = _feedback(trajectory.segments, confidence="high", negative=True)
    high_positive = _feedback(trajectory.segments, confidence="high", negative=False)
    medium_negative = _feedback(trajectory.segments, confidence="medium", negative=True)

    conflict = (
        (positive and negative) or (positive and high_negative) or (negative and high_positive)
    )
    if conflict:
        return Outcome(
            status="unknown",
            basis="attestation",
            confidence="low",
            state="provisional",
            conflict=True,
            evidence=(_evidence("signal", "conflicting_attestation"),),
        )

    if negative or downstream is False or high_negative:
        evidence = [_evidence("signal", "explicit_negative")] if negative else []
        evidence.extend(
            _evidence("feedback", "retry/correction", segment.start_turn)
            for segment in high_negative
        )
        if downstream is False:
            evidence.append(_evidence("signal", "downstream_ok=false"))
        return Outcome(
            status="fail",
            basis="attestation",
            confidence="high",
            failure_mode="rejected",
            state="confirmed",
            evidence=tuple(evidence),
        )

    if rework >= 1 or medium_negative:
        evidence = [_evidence("signal", "rework_count")] if rework >= 1 else []
        evidence.extend(
            _evidence("feedback", "retry/correction", segment.start_turn)
            for segment in medium_negative
        )
        return Outcome(
            status="fail",
            basis="rule",
            confidence="medium",
            failure_mode="rejected",
            state="provisional",
            evidence=tuple(evidence),
        )

    if trajectory.terminated_by in {"error", "timeout"}:
        return Outcome(
            status="fail",
            basis="rule",
            confidence="medium",
            failure_mode="incomplete",
            state="provisional",
            evidence=(_evidence("signal", f"terminated_by={trajectory.terminated_by}"),),
        )

    if positive or downstream is True or adopted is True or high_positive:
        evidence = [_evidence("signal", "explicit_positive")] if positive else []
        if downstream is True:
            evidence.append(_evidence("signal", "downstream_ok=true"))
        if adopted is True:
            evidence.append(_evidence("signal", "adopted_hint=true"))
        evidence.extend(
            _evidence("feedback", "acceptance", segment.start_turn) for segment in high_positive
        )
        return Outcome(
            status="pass",
            basis="attestation",
            confidence="medium",
            state="provisional",
            evidence=tuple(evidence),
        )

    return Outcome(status="unknown", basis="none", confidence="low", state="provisional")


def _write_json(path: Path, value: Any) -> None:
    text = json.dumps(value, ensure_ascii=False, indent=2, sort_keys=False) + "\n"
    with path.open("w", encoding="utf-8", newline="\n") as handle:
        handle.write(text)


def _write_outcome(root: Path, record: OutcomeRecord) -> None:
    root.mkdir(parents=True, exist_ok=True)
    target = root / f"{record.trajectory.traj_id}.json"
    handle, temp_name = tempfile.mkstemp(prefix=".outcome.", suffix=".tmp", dir=root)
    os.close(handle)
    temp = Path(temp_name)
    payload = {
        "traj_id": record.trajectory.traj_id,
        "session_id": record.trajectory.session_id,
        "outcome": {
            "status": record.outcome.status,
            "basis": record.outcome.basis,
            "confidence": record.outcome.confidence,
            "failure_mode": record.outcome.failure_mode,
            "state": record.outcome.state,
            "conflict": record.outcome.conflict,
            "evidence": list(record.outcome.evidence),
        },
        "segments": [
            {
                "index": segment.index,
                "start_turn": segment.start_turn,
                "end_turn": segment.end_turn,
                "kind": segment.kind,
                "feedback": segment.feedback,
            }
            for segment in record.trajectory.segments
        ],
    }
    try:
        _write_json(temp, payload)
        os.replace(temp, target)
    except OSError:
        temp.unlink(missing_ok=True)
        raise


def derive_outcomes(
    report: GoalFilterReport,
    *,
    outcome_root: str | Path | None = None,
) -> tuple[OutcomeRecord, ...]:
    """只对 ``included`` 轨迹派生 outcome；其余不产生结论文件。"""
    records = tuple(
        OutcomeRecord(trajectory=item.trajectory, outcome=derive_outcome(item.trajectory))
        for item in report.included
    )
    if outcome_root is not None:
        root = Path(outcome_root)
        for record in records:
            _write_outcome(root, record)
    return records
