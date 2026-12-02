# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""Q3 判定与 Q4 报告：归一化、三档 verdict、V1–V9 自检。"""

from __future__ import annotations

import pytest

from ghrah.subject.quality.checks import OPERATION_CHECKS
from ghrah.subject.quality.errors import QualityReportError
from ghrah.subject.quality.models import (
    EngineInfo,
    GroupCounts,
    ItemStatus,
    Severity,
    StaticItem,
    Verdict,
)
from ghrah.subject.quality.report import (
    build_report,
    dump_report,
    normalize_skill_items,
    validate_report,
)
from ghrah.subject.quality.task import build_task
from ghrah.subject.quality.verdict import RULES_VERSION

from .domain_helpers import all_pass_items, failing_item, make_package

ENGINE = EngineInfo(kind="fake", model="fake", prompt_version="fake")


def _task(tmp_path):
    package = make_package(tmp_path / "pkg")
    task, _ = build_task(package=package, check_id="a" * 32, created_at="2026-01-01T00:00:00Z")
    return task


def test_all_pass_yields_pass(tmp_path):
    report = build_report(task=_task(tmp_path), items=all_pass_items(), engine=ENGINE)

    assert report.verdict is Verdict.PASS
    assert report.admissible_for_evolution is True
    assert report.static.skill.counts == GroupCounts(passed=6)
    assert report.unresolved == []
    assert report.static.operation.status == "reserved"
    assert len(report.static.operation.items) == len(OPERATION_CHECKS)
    assert all(item.severity is Severity.INFO for item in report.static.operation.items)
    assert report.static.skill.reserved[0].id == "S5"


def test_model_failure_is_advisory_not_blocking(tmp_path):
    """模型判定统一按建议级：high fail 也只会得到 pass_with_warn，不阻断准入。"""

    items = all_pass_items()
    items[0] = failing_item("S1", severity=Severity.HIGH, suggestion="补齐 frontmatter 的 name")
    report = build_report(task=_task(tmp_path), items=items, engine=ENGINE)

    assert report.verdict is Verdict.PASS_WITH_WARN
    assert report.admissible_for_evolution is True
    assert report.static.skill.counts.fail == 1
    failing = report.static.skill.items[0]
    assert failing.suggestion == "补齐 frontmatter 的 name"
    assert failing.criterion  # 检查点说明由 rubric 填入


def test_every_skill_item_carries_its_criterion(tmp_path):
    report = build_report(task=_task(tmp_path), items=all_pass_items(), engine=ENGINE)

    assert all(item.criterion for item in report.static.skill.items)


def test_warn_failure_passes_with_warning(tmp_path):
    items = all_pass_items()
    items[-1] = failing_item("S7", severity=Severity.WARN)
    report = build_report(task=_task(tmp_path), items=items, engine=ENGINE)

    assert report.verdict is Verdict.PASS_WITH_WARN
    assert report.admissible_for_evolution is True
    assert report.static.skill.counts.warn == 1


def test_missing_items_are_filled_as_skip_and_listed_unresolved(tmp_path):
    report = build_report(task=_task(tmp_path), items=[], engine=ENGINE)

    assert [item.id for item in report.static.skill.items] == ["S1", "S2", "S3", "S4", "S6", "S7"]
    assert all(item.status is ItemStatus.SKIP for item in report.static.skill.items)
    assert report.unresolved == ["S1", "S2", "S3", "S4", "S6", "S7"]
    # skip 不降级：环境问题不误杀。
    assert report.verdict is Verdict.PASS


def test_unknown_and_duplicate_ids_are_dropped(tmp_path):
    items = [
        *all_pass_items(),
        StaticItem(
            id="S9",
            name="虚构项",
            severity=Severity.HIGH,
            status=ItemStatus.FAIL,
            detail="不该出现",
            location="x:1",
        ),
    ]
    report = build_report(task=_task(tmp_path), items=items, engine=ENGINE)

    assert "S9" not in {item.id for item in report.static.skill.items}
    assert report.verdict is Verdict.PASS


def test_severity_outside_rubric_is_coerced(tmp_path):
    items = all_pass_items()
    items[-1] = failing_item("S7", severity=Severity.HIGH)
    normalized = normalize_skill_items(_task(tmp_path), items)

    s7 = next(item for item in normalized if item.id == "S7")
    assert s7.severity is Severity.WARN
    assert "严重级已按检查项定义收敛" in s7.detail
    assert build_report(task=_task(tmp_path), items=items, engine=ENGINE).verdict is (
        Verdict.PASS_WITH_WARN
    )


def test_missing_location_downgrades_to_skip(tmp_path):
    items = all_pass_items()
    items[1] = failing_item("S2", location="")
    normalized = normalize_skill_items(_task(tmp_path), items)

    s2 = next(item for item in normalized if item.id == "S2")
    assert s2.status is ItemStatus.SKIP
    assert s2.location  # 兜底到正文路径


def test_score_wording_is_rejected(tmp_path):
    items = all_pass_items()
    items[0] = failing_item("S1", detail="质量得分 85 分，明显偏低")
    with pytest.raises(QualityReportError, match="V6"):
        build_report(task=_task(tmp_path), items=items, engine=ENGINE)


def test_clearly_ok_wording_with_percent_is_rejected(tmp_path):
    items = all_pass_items()
    items[0] = items[0].model_copy(update={"detail": "覆盖率 100%，这个说法也不该出现"})
    with pytest.raises(QualityReportError, match="V6"):
        build_report(task=_task(tmp_path), items=items, engine=ENGINE)


def test_report_records_current_rules_version(tmp_path):
    report = build_report(task=_task(tmp_path), items=all_pass_items(), engine=ENGINE)
    assert report.rules_version == RULES_VERSION


def test_legacy_report_is_readable_under_new_rules(tmp_path):
    """历史报告（旧口径 reject、无 rules_version）不应被今天的规则重算炸掉。"""

    report = build_report(task=_task(tmp_path), items=all_pass_items(), engine=ENGINE)
    legacy = report.model_copy(
        update={
            "verdict": Verdict.REJECT,
            "admissible_for_evolution": False,
            "rules_version": "",
        }
    )
    validate_report(legacy)


def test_verdict_cannot_be_overridden(tmp_path):
    report = build_report(task=_task(tmp_path), items=all_pass_items(), engine=ENGINE)
    tampered = report.model_copy(update={"verdict": Verdict.REJECT})

    with pytest.raises(QualityReportError, match="V5"):
        validate_report(tampered)


def test_reserved_group_must_not_carry_high_severity(tmp_path):
    report = build_report(task=_task(tmp_path), items=all_pass_items(), engine=ENGINE)
    tampered_items = list(report.static.operation.items)
    tampered_items[0] = tampered_items[0].model_copy(update={"severity": Severity.HIGH})
    tampered = report.model_copy(
        update={
            "static": report.static.model_copy(
                update={
                    "operation": report.static.operation.model_copy(
                        update={"items": tampered_items}
                    )
                }
            )
        }
    )

    with pytest.raises(QualityReportError, match="V7"):
        validate_report(tampered)


def test_report_yaml_uses_pass_alias_and_keeps_reserved(tmp_path):
    report = build_report(task=_task(tmp_path), items=all_pass_items(), engine=ENGINE)
    text = dump_report(report)

    assert "pass: 6" in text
    assert "reserved" in text
    assert "S5" in text
    assert "verdict: pass" in text
    assert "reproducible: false" in text


def test_empty_operations_marked_in_placeholder_detail(tmp_path):
    report = build_report(task=_task(tmp_path), items=all_pass_items(), engine=ENGINE)
    assert all("本包无 operation 成员" in item.detail for item in report.static.operation.items)
