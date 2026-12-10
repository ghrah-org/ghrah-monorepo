# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""会话级 label 的确定性规则与 unknown 模型兜底。

规则部分只消费轨迹重建的 ``signals`` 与 ``segments[].feedback``；规则无法定性的
``unknown`` 可由注入的 ``LabelJudge`` 再判一次，仍无法判定则丢弃。
T1 验收器与 T4 评判尚未接入；当前规则覆盖 T2/T3。
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

from ghrah.subject.evolution.core.domain.models import (
    GoalFilterReport,
    Label,
    LabelRecord,
    Segment,
    SessionTrajectory,
)
from ghrah.subject.evolution.core.domain.ports import LabelJudge

__all__ = ["derive_label", "derive_labels", "load_labels"]

logger = logging.getLogger(__name__)

# 用户反馈里只有这两种关系算否定；"acceptance" 才算肯定。
_NEGATIVE_RELATIONS = frozenset({"retry", "correction"})
# 外部标签账本的兼容读取格式；任务态 label 直接进入 task_state。
_LABELS_FILE = "records.json"


def _feedback(
    segments: tuple[Segment, ...],
    *,
    confidence: str,
    negative: bool,
) -> list[Segment]:
    """筛选指定置信度的用户反馈片段。

    negative 只认 ``retry`` / ``correction`` 这类否定关系；positive 只认
    ``acceptance``。低置信度反馈不参与硬失败判断，避免一条模糊反馈把成功轨迹
    直接判死。
    """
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


def derive_label(trajectory: SessionTrajectory) -> Label:
    """按规则表派生一条会话的 label。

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

    # 冲突优先：正负证据同时存在时，不猜哪条更可信，直接留给模型或人工处理。
    conflict = (
        (positive and negative) or (positive and high_negative) or (negative and high_positive)
    )
    if conflict:
        return Label(
            status="unknown",
            basis="attestation",
            confidence="low",
            state="provisional",
            conflict=True,
            evidence=(_evidence("signal", "conflicting_attestation"),),
        )

    # 强失败：用户明确否定、下游明确失败，或高置信度的 retry/correction。
    if negative or downstream is False or high_negative:
        evidence = [_evidence("signal", "explicit_negative")] if negative else []
        evidence.extend(
            _evidence("feedback", "retry/correction", segment.start_turn)
            for segment in high_negative
        )
        if downstream is False:
            evidence.append(_evidence("signal", "downstream_ok=false"))
        return Label(
            status="fail",
            basis="attestation",
            confidence="high",
            failure_mode="rejected",
            state="confirmed",
            evidence=tuple(evidence),
        )

    # 弱失败：发生返工或中置信度否定；结论仍标 provisional，便于后续证据覆盖。
    if rework >= 1 or medium_negative:
        evidence = [_evidence("signal", "rework_count")] if rework >= 1 else []
        evidence.extend(
            _evidence("feedback", "retry/correction", segment.start_turn)
            for segment in medium_negative
        )
        return Label(
            status="fail",
            basis="rule",
            confidence="medium",
            failure_mode="rejected",
            state="provisional",
            evidence=tuple(evidence),
        )

    # 会话不是正常结束：即便没有用户反馈，也按未完成处理。
    if trajectory.terminated_by in {"error", "timeout"}:
        return Label(
            status="fail",
            basis="rule",
            confidence="medium",
            failure_mode="incomplete",
            state="provisional",
            evidence=(_evidence("signal", f"terminated_by={trajectory.terminated_by}"),),
        )

    # 成功：显式肯定、下游成功、已采纳，或高置信度 acceptance 反馈。
    if positive or downstream is True or adopted is True or high_positive:
        evidence = [_evidence("signal", "explicit_positive")] if positive else []
        if downstream is True:
            evidence.append(_evidence("signal", "downstream_ok=true"))
        if adopted is True:
            evidence.append(_evidence("signal", "adopted_hint=true"))
        evidence.extend(
            _evidence("feedback", "acceptance", segment.start_turn) for segment in high_positive
        )
        return Label(
            status="pass",
            basis="attestation",
            confidence="medium",
            state="provisional",
            evidence=tuple(evidence),
        )

    # 规则没有拿到任何可定性证据；留给 LabelJudge 兜底，或最终丢弃。
    return Label(status="unknown", basis="none", confidence="low", state="provisional")


def _label_from_payload(payload: dict[str, Any]) -> Label:
    label = payload.get("label")
    if not isinstance(label, dict):
        return Label(status="unknown", basis="none", confidence="low")
    return Label(
        status=str(label.get("status", "unknown")),
        basis=str(label.get("basis", "none")),
        confidence=str(label.get("confidence", "low")),
        failure_mode=label.get("failure_mode"),
        state=str(label.get("state", "provisional")),
        conflict=bool(label.get("conflict", False)),
        evidence=tuple(label.get("evidence", ())),
    )


def load_labels(label_root: str | Path) -> dict[str, Label]:
    """读取 ``records.json``；兼容旧的逐轨迹 JSON 文件布局。

    新布局优先；只有单文件不存在时才回退到 ``*.json``，防止新旧目录混用时
    同一条轨迹出现两份来源。
    """
    root = Path(label_root)
    labels: dict[str, Label] = {}
    records_path = root / _LABELS_FILE
    if records_path.is_file():
        payload = json.loads(records_path.read_text(encoding="utf-8"))
        items = payload.get("records") if isinstance(payload, dict) else payload
        if isinstance(items, list):
            for item in items:
                if not isinstance(item, dict):
                    continue
                traj_id = str(item.get("traj_id", ""))
                if traj_id:
                    labels[traj_id] = _label_from_payload(item)
        return labels

    for path in sorted(root.glob("*.json")):
        payload = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(payload, dict):
            continue
        labels[str(payload.get("traj_id", path.stem))] = _label_from_payload(payload)
    return labels


def derive_labels(
    report: GoalFilterReport,
    *,
    judge: LabelJudge | None = None,
) -> tuple[LabelRecord, ...]:
    """对 ``included`` 轨迹派生 label；可选用模型判定规则无法定性的 unknown。

    ``judge`` 为空时保留规则产出的 unknown（兼容旧调用）；提供时只把 unknown 送模型，
    模型仍无法判定的轨迹直接丢弃，不进入后续分析。
    """
    # 第一步：所有 included 轨迹先走确定性规则，规则结果不因模型兜底而丢失。
    records = tuple(
        LabelRecord(trajectory=item.trajectory, label=derive_label(item.trajectory))
        for item in report.included
    )
    if judge is not None:
        # 第二步：只把规则判成 unknown 的轨迹送模型，已定性的轨迹不重复调用。
        unknown = tuple(record.trajectory for record in records if record.label.status == "unknown")
        if unknown:
            resolved = judge.judge_batch(unknown)
            final_records: list[LabelRecord] = []
            for record in records:
                if record.label.status != "unknown":
                    final_records.append(record)
                    continue
                label = resolved.get(record.trajectory.traj_id)
                # 模型没返回、或仍返回 unknown，都按无效数据处理，直接丢弃。
                if label is None or label.status not in {"pass", "fail"}:
                    continue
                final_records.append(LabelRecord(trajectory=record.trajectory, label=label))
            base_known = len(records) - len(unknown)
            discarded = len(unknown) - (len(final_records) - base_known)
            logger.info(
                "标签模型判定 待定=%s 丢弃=%s 最终=%s",
                len(unknown),
                discarded,
                len(final_records),
            )
            records = tuple(final_records)
    return records
