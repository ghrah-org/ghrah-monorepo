# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""Q4 报告产出：归一化、自检（V1–V9）、落盘形状。

报告是下游（自进化模块）的输入契约，所以这里做两件事：

1. **归一化**：不管引擎交回来什么，报告里出现的一定是「六项齐全、编号有序、
   严重级在 rubric 范围内」的形状；缺失的项记 ``skip`` 并进 ``unresolved``。
2. **自检**：任何一条规则不满足就抛 :class:`QualityReportError`，**绝不写出非法
   报告**——坏报告比没有报告更危险。
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Any

import yaml

from ghrah.subject.quality.checks import SKILL_CHECKS, operation_placeholder_items, reserved_items
from ghrah.subject.quality.errors import QualityReportError
from ghrah.subject.quality.models import (
    CheckReport,
    CheckTask,
    EngineInfo,
    GroupCounts,
    GroupStatus,
    ItemStatus,
    OperationGroup,
    Severity,
    SkillGroup,
    StaticItem,
    StaticReport,
    Verdict,
)
from ghrah.subject.quality.verdict import RULES_VERSION, decide_verdict, unresolved_ids

__all__ = [
    "FORBIDDEN_SCORE_WORDS",
    "build_report",
    "dump_report",
    "normalize_skill_items",
    "validate_report",
]

_SHA256_PATTERN = re.compile(r"^sha256:[0-9a-f]{64}$")

FORBIDDEN_SCORE_WORDS = re.compile(
    r"(?i)\b(?:score|rating|grade)\b|分数|评分|得分|评级|百分制|加权总分"
)
"""不产分数的落地判据：报告里不允许出现任何分数/评级措辞。"""

_SCORE_NUMBER = re.compile(r"\d+(?:\.\d+)?\s*(?:分|/100|points?|%)")
"""数字分数形态：``85 分``、``85/100``、``85%``。"""


def normalize_skill_items(task: CheckTask, items: Sequence[StaticItem]) -> list[StaticItem]:
    """把引擎产出的检查项归一成报告的 skill 组形状。

    规则：

    - 只保留 rubric 里声明的编号，顺序按 rubric；
    - 未知编号丢弃；重复编号取第一条；
    - 严重级不在该项允许集合内 → 收敛到最严格档并注明；
    - 缺 ``location`` → 该项记 ``skip``（V1 的语义是"降级"，不是"拒绝报告"）；
    - 缺失的编号补一条 ``skip``，让报告形状与覆盖声明一致。

    Args:
        task: 检查任务（提供正文路径作为 location 兜底）
        items: 引擎产出的检查项

    Returns:
        有序、齐全的 skill 组检查项
    """

    by_id: dict[str, StaticItem] = {}
    for item in items:
        by_id.setdefault(item.id, item)

    fallback_location = task.skill.body or "SKILL.md"
    normalized: list[StaticItem] = []
    for spec in SKILL_CHECKS:
        found = by_id.get(spec.check_id)
        if found is None:
            normalized.append(
                StaticItem(
                    id=spec.check_id,
                    name=spec.name,
                    severity=spec.severities[0],
                    status=ItemStatus.SKIP,
                    detail="未产出该检查项的结论",
                    location=fallback_location,
                    criterion=spec.criterion,
                )
            )
            continue
        item = found
        severity = item.severity
        if severity not in spec.severities:
            severity = spec.severities[0]
            item = item.model_copy(
                update={"detail": _append(item.detail, "严重级已按检查项定义收敛")}
            )
        location = item.location or fallback_location
        if not item.location:
            item = item.model_copy(
                update={
                    "status": ItemStatus.SKIP,
                    "detail": _append(item.detail, "缺少 location，按规则降级为 skip"),
                }
            )
        normalized.append(
            item.model_copy(
                update={
                    "name": spec.name,
                    "severity": severity,
                    "location": location,
                    "criterion": spec.criterion,
                }
            )
        )
    return normalized


def _append(detail: str, note: str) -> str:
    """把附加说明接到 detail 末尾（保持一句话）。"""

    if not detail:
        return note
    return f"{detail}（{note}）"


def build_report(
    *,
    task: CheckTask,
    items: Sequence[StaticItem],
    engine: EngineInfo,
    reproducible: bool = False,
) -> CheckReport:
    """组装报告。

    Args:
        task: 检查任务
        items: 引擎产出的 skill 组检查项
        engine: 引擎信息（可复现性声明的一部分）
        reproducible: 引擎是否可复现（模型判定恒为 False）

    Returns:
        已通过自检的报告
    """

    skill_items = normalize_skill_items(task, items)
    skill_group = SkillGroup(
        counts=GroupCounts.of(skill_items),
        items=skill_items,
        reserved=reserved_items(),
    )
    operation_group = OperationGroup(
        status=GroupStatus.RESERVED,
        items=operation_placeholder_items(bool(task.members.operations)),
    )
    verdict = decide_verdict(skill_items)
    report = CheckReport(
        check_id=task.check_id,
        ability=task.ability.full_name,
        ability_version=task.ability.version,
        target_skill=task.target_skill,
        sha256=task.ability.sha256,
        skill_sha256=task.skill.sha256,
        coverage=task.coverage,
        engine=engine,
        reproducible=reproducible,
        static=StaticReport(skill=skill_group, operation=operation_group),
        unresolved=unresolved_ids(skill_items),
        verdict=verdict,
        admissible_for_evolution=verdict is not Verdict.REJECT,
        rules_version=RULES_VERSION,
    )
    validate_report(report)
    return report


def validate_report(report: CheckReport) -> None:
    """报告自检 V1–V9。

    Args:
        report: 待校验的报告

    Raises:
        QualityReportError: 任一条不满足（带规则编号）
    """

    skill_items = report.static.skill.items

    # V1 每条检查项必须有 location。
    for item in skill_items:
        if not item.location:
            raise QualityReportError(f"V1: {item.id} 缺少 location")

    # V2 severity 只能是 high / warn / info（模型类型保证，仍显式复核）。
    for item in skill_items:
        _check_severity(item.id, item.severity)

    # V3 必须记录版本与两枚哈希。
    if not report.ability_version:
        raise QualityReportError("V3: 缺少 ability_version")
    if not _SHA256_PATTERN.fullmatch(report.sha256):
        raise QualityReportError("V3: 包级 sha256 形状非法")
    if not _SHA256_PATTERN.fullmatch(report.skill_sha256):
        raise QualityReportError("V3: 成员级 skill_sha256 形状非法")

    # V4 包级摘要覆盖全树——形状已保证；此处确认它与成员摘要不互相替代。
    if report.sha256 == report.skill_sha256:
        raise QualityReportError("V4: 包级与成员级摘要相同，说明只算了成员内容")

    # V5 verdict 只能由规则产生。
    #
    # 规则版本化：报告里记着产出它的规则版本（``rules_version``）。历史报告是当时口径的
    # 历史记录，不能拿今天的规则重算——否则改一次判定语义，所有旧报告都会在校验时炸掉。
    # 所以只对当前版本严格重算；老报告只校验 verdict 与 admissible 自洽。
    if report.rules_version == RULES_VERSION:
        expected = decide_verdict(skill_items)
        if report.verdict is not expected:
            raise QualityReportError(
                f"V5: verdict 与规则不一致（报告 {report.verdict} / 规则 {expected}）",
            )
        if report.admissible_for_evolution is not (expected is not Verdict.REJECT):
            raise QualityReportError("V5: admissible_for_evolution 与 verdict 不一致")
    elif report.admissible_for_evolution is not (report.verdict is not Verdict.REJECT):
        raise QualityReportError("V5: admissible_for_evolution 与 verdict 不一致")

    # V6 不得出现分数、评级、百分制。
    _check_no_scores(report)

    # V7 must 含 coverage；reserved 组不得出现 high。
    if report.coverage.operation is not GroupStatus.RESERVED:
        raise QualityReportError("V7: operation 组在本版必须为 reserved")
    for item in report.static.operation.items:
        if item.severity is Severity.HIGH:
            raise QualityReportError(f"V7: 预留组 {item.id} 出现了 high 严重级")

    # V8 operation 组状态只能是 reserved / implemented（枚举保证，显式复核）。
    if report.static.operation.status not in (GroupStatus.RESERVED, GroupStatus.IMPLEMENTED):
        raise QualityReportError("V8: operation 组状态非法")

    # V9 必须声明产出它的引擎。
    if not report.engine.kind:
        raise QualityReportError("V9: 缺少 engine.kind")


def _check_severity(check_id: str, severity: Severity) -> None:
    """复核严重级枚举。"""

    if severity not in (Severity.HIGH, Severity.WARN, Severity.INFO):
        raise QualityReportError(f"V2: {check_id} 的 severity 非法: {severity}")


def _check_no_scores(report: CheckReport) -> None:
    """扫描报告里的自由文本，禁止出现分数/评级措辞。"""

    items = [*report.static.skill.items, *report.static.operation.items]
    for item in items:
        texts = [item.detail, *item.evidence]
        for text in texts:
            if FORBIDDEN_SCORE_WORDS.search(text) or _SCORE_NUMBER.search(text):
                raise QualityReportError(f"V6: {item.id} 的文本含分数/评级措辞: {text!r}")


def dump_report(report: CheckReport) -> str:
    """把报告序列化成稳定的 YAML 文本。

    计数字段按别名输出（``pass``），与报告契约一致；不排序键，保持结构可读。
    """

    payload: dict[str, Any] = report.model_dump(mode="json", by_alias=True, exclude_none=True)
    text: str = yaml.safe_dump(payload, allow_unicode=True, sort_keys=False, width=100)
    return text
