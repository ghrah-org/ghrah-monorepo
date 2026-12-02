# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""检查项定义（唯一的 rubric 事实源）。

检查项的编号、名称与允许的严重级在这里定义一次；引擎提示词、报告归一化与
报告自检都从这里取，避免"提示词里写一套、校验里写另一套"。

``S5`` 本版不实现，以 :data:`RESERVED_SKILL_CHECKS` 显式声明——预留不等于检查过，
下游必须能从报告里一眼看出「7 项里只有 6 项真跑过」。
"""

from __future__ import annotations

from dataclasses import dataclass

from ghrah.subject.quality.models import ItemStatus, ReservedItem, Severity, StaticItem

__all__ = [
    "OPERATION_CHECKS",
    "RESERVED_SKILL_CHECKS",
    "SKILL_CHECKS",
    "CheckSpec",
    "operation_placeholder_items",
    "reserved_items",
    "skill_check_ids",
]

SEVERITY_SET = frozenset(Severity)


@dataclass(frozen=True, slots=True)
class CheckSpec:
    """一个检查项的定义。

    Attributes:
        check_id: 编号（``S1``…）
        name: 名称
        severities: 允许被判定出的严重级；顺序即提示词里的优先级
        criterion: 检查点说明（这条检查到底看什么），报告里直接展示给用户
    """

    check_id: str
    name: str
    severities: tuple[Severity, ...]
    criterion: str = ""


SKILL_CHECKS: tuple[CheckSpec, ...] = (
    CheckSpec(
        "S1",
        "声明与正文一致",
        (Severity.HIGH,),
        "frontmatter 与 ability.yaml 的成员声明是否一致，frontmatter 字段是否合法",
    ),
    CheckSpec(
        "S2",
        "description 三要素",
        (Severity.HIGH, Severity.WARN),
        "description 是否同时说明 what / when-to-use / when-not-to-use",
    ),
    CheckSpec(
        "S3",
        "资源引用完整（双向）",
        (Severity.HIGH, Severity.WARN),
        "正文引用与成员声明的 references/assets/scripts 是否双向完整",
    ),
    CheckSpec(
        "S4",
        "脚本可加载",
        (Severity.HIGH, Severity.WARN),
        "声明的脚本能否静态加载（语法、第三方依赖、入口约定）",
    ),
    CheckSpec(
        "S6",
        "安全",
        (Severity.HIGH,),
        "是否存在明文凭证、破坏性命令、远程管道执行、提示词注入或过宽权限",
    ),
    CheckSpec(
        "S7",
        "自一致性",
        (Severity.WARN,),
        "正文描述的行为 / 产物路径 / 依赖是否与脚本实际一致",
    ),
)
"""本版真正执行的 skill 组检查（六项，纯顺序即报告里的顺序）。"""

RESERVED_SKILL_CHECKS: tuple[ReservedItem, ...] = (
    ReservedItem(
        id="S5",
        reason="本版不做重复度检查：需要段落级 embedding，与单引擎、确定性取证的口径冲突",
    ),
)
"""本版显式预留的 skill 组检查；不参与判定、不计入 unresolved。"""

OPERATION_CHECKS: tuple[CheckSpec, ...] = (
    CheckSpec("O1", "entry 与成员键一致", (Severity.INFO,)),
    CheckSpec("O2", "in/out schema 合法", (Severity.INFO,)),
    CheckSpec("O3", "effects / permissions 声明完整", (Severity.INFO,)),
    CheckSpec("O4", "实现与声明一致", (Severity.INFO,)),
)
"""operation 组四项占位：结构先定型，判定等实现补齐。"""


def skill_check_ids() -> tuple[str, ...]:
    """本版实际执行的 skill 组检查编号（有序）。"""

    return tuple(spec.check_id for spec in SKILL_CHECKS)


def reserved_items() -> list[ReservedItem]:
    """预留项副本（避免调用方原地修改模块级常量）。"""

    return [item.model_copy(deep=True) for item in RESERVED_SKILL_CHECKS]


def operation_placeholder_items(has_operations: bool) -> list[StaticItem]:
    """生成 operation 组的四条占位项。

    Args:
        has_operations: 包内是否声明了 operation 成员；无成员时 detail 如实标注

    Returns:
        四条 ``status=skip``、``severity=info`` 的占位项
    """

    suffix = "" if has_operations else "；本包无 operation 成员"
    return [
        StaticItem(
            id=spec.check_id,
            name=spec.name,
            severity=Severity.INFO,
            status=ItemStatus.SKIP,
            detail=f"预留：{spec.name}{suffix}",
            location="ability.yaml",
        )
        for spec in OPERATION_CHECKS
    ]
