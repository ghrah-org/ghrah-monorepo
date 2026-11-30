# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""Q3 准入判定：只看 skill 组，二值结论，不产总分。

规则只有三条，且是**唯一**产生 ``verdict`` 的路径——调用方不许手工赋值（V5）。
"""

from __future__ import annotations

from collections.abc import Sequence

from ghrah.quality.models import ItemStatus, Severity, StaticItem, Verdict

__all__ = ["decide_verdict", "unresolved_ids"]


def decide_verdict(items: Sequence[StaticItem]) -> Verdict:
    """把 skill 组结果映射成准入结论。

    Args:
        items: skill 组检查项

    Returns:
        任一 high 失败 → ``reject``；无 high 失败但有 warn 失败 → ``pass_with_warn``；
        其余（含全 pass 与 skip）→ ``pass``
    """

    for item in items:
        if item.status is ItemStatus.FAIL and item.severity is Severity.HIGH:
            return Verdict.REJECT
    for item in items:
        if item.status is ItemStatus.FAIL and item.severity is Severity.WARN:
            return Verdict.PASS_WITH_WARN
    return Verdict.PASS


def unresolved_ids(items: Sequence[StaticItem]) -> list[str]:
    """无法裁决的检查项编号（``skip``）。

    ``skip`` 不降低 verdict——环境问题不该误杀一个包；但它必须进 ``unresolved``，
    否则"没报错"会被读成"查过了"。
    """

    return [item.id for item in items if item.status is ItemStatus.SKIP]
