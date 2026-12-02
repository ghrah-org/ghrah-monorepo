# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""权限审查层的数据形状：事实、意图、判定与一次调用的钉住结果。"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ghrah.protocol.permission_control import (
    PermissionEffect,
    PermissionMode,
    PermissionPolicy,
)

from ghrah.ability.paths import is_subpath
from ghrah.ability.permissions.scope import EffectivePermission

__all__ = [
    "CallIntent",
    "PermissionDecision",
    "PermissionFacts",
    "PermissionVerdict",
    "arguments_digest",
    "deployment_roots",
    "intersect_roots",
]


def deployment_roots(
    workspace_root: str | None, filesystem_roots: tuple[str, ...]
) -> tuple[str, ...]:
    """部署包络根：显式文件根优先，否则回落到工作区根。

    Args:
        workspace_root: 部署默认工作区根。
        filesystem_roots: 部署显式配置的文件硬边界。

    Returns:
        绝对化并去重的根；都未配置时为空。
    """
    if filesystem_roots:
        candidates = filesystem_roots
    elif workspace_root:
        candidates = (workspace_root,)
    else:
        return ()
    return tuple(sorted({str(Path(item).resolve()) for item in candidates}))


def arguments_digest(arguments: dict[str, Any]) -> str:
    """把调用参数归一成稳定摘要，用于复核审批后参数是否被改写。

    Args:
        arguments: 本次调用的参数。

    Returns:
        以排序 JSON 计算的十六进制 SHA-256 摘要。
    """
    payload = json.dumps(
        arguments,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def intersect_roots(grant: tuple[str, ...], ceiling: tuple[str, ...]) -> tuple[str, ...]:
    """按目录包含关系求授予根与部署包络的交集。

    两侧都保留更窄的一方；空包络表示部署未声明天花板，此时授予根即有效根。

    Args:
        grant: 关系库中的授予根。
        ceiling: 部署包络根。

    Returns:
        去重且排序后的有效根。
    """
    if not ceiling:
        return tuple(sorted(set(grant)))
    if not grant:
        return ()
    effective: set[str] = set()
    for granted in grant:
        for bound in ceiling:
            if is_subpath(granted, bound):
                effective.add(granted)
            elif is_subpath(bound, granted):
                effective.add(bound)
    return tuple(sorted(effective))


@dataclass(frozen=True)
class PermissionFacts:
    """一次审查可读取的确定性事实，不包含任何数据库或运行时对象。

    Attributes:
        ceiling: 部署包络根（工作区根或显式文件根）。
        grant: 关系库授予的根。
        effective: 包络与授予的交集，路径判定的硬边界。
        scope: 成员声明合并后的有效权限范围。
        mode: 本次调用钉住的模式。
        policy_revision: 本次调用钉住的策略修订。
        workspace_root: 相对路径与规则前缀的解释基准。
        required: 该成员声明必须具备的能力名。
        mutation: 该成员是否可能产生修改类副作用。
        auto_approved: 兼容层中部署强制放行的成员。
        require_approval_by_default: 兼容层中未声明审批要求时的兜底策略。
        safe_extra_commands: 部署方追加的基础命令 safe 白名单。
        safe_extra_sub_commands: 部署方追加的子命令 safe 白名单。
        shell_allow: 本次审查读到的项目命令记忆。
    """

    ceiling: tuple[str, ...] = ()
    grant: tuple[str, ...] = ()
    effective: tuple[str, ...] = ()
    scope: EffectivePermission = field(default_factory=EffectivePermission)
    mode: PermissionMode = PermissionMode.NORMAL
    policy_revision: int = 0
    workspace_root: str | None = None
    required: tuple[str, ...] = ()
    mutation: bool = False
    auto_approved: bool = False
    require_approval_by_default: bool = True
    safe_extra_commands: tuple[str, ...] = ()
    safe_extra_sub_commands: tuple[tuple[str, tuple[str, ...]], ...] = ()
    shell_allow: tuple[tuple[str, str], ...] = ()
    confined_shell: bool = False


@dataclass(frozen=True)
class CallIntent:
    """从一次受信调用提取出的、与判定相关的意图。

    Attributes:
        member: 成员键。
        member_type: 成员类型（``operation`` / ``mcp``）。
        paths: 已解析的绝对路径；空表示该成员没有路径资源。
        command: 命令原文；非命令成员为 ``None``。
        command_base: 归一后的基础命令。
        command_sub: 归一后的子命令。
        working_dir: 命令工作目录。
        mutation: 该成员是否可能产生修改类副作用。
        undecidable: 是否无法可靠提取意图（必须 fail-closed）。
        reason: 不可判定时的人类可读原因。
        arguments_digest: 参数稳定摘要。
    """

    member: str = ""
    member_type: str = "operation"
    paths: tuple[str, ...] = ()
    command: str | None = None
    command_base: str = ""
    command_sub: str | None = None
    working_dir: str | None = None
    mutation: bool = False
    undecidable: bool = False
    reason: str = ""
    arguments_digest: str = ""


@dataclass(frozen=True)
class PermissionVerdict:
    """一次三态判定的结果及其依据。

    Attributes:
        decision: 三态判定。
        reason: 人类可读原因。
        matched_rule_id: 命中的规则 ID；未命中规则时为 ``None``。
        policy_revision: 本次判定钉住的策略修订。
        constraint: 强制能力接入后的放行约束；本次不接，保留字段。
        arguments_digest: 被判定参数的摘要。
    """

    decision: PermissionEffect
    reason: str
    matched_rule_id: str | None = None
    policy_revision: int = 0
    constraint: str | None = None
    arguments_digest: str = ""


@dataclass(frozen=True)
class PermissionDecision:
    """一次调用的钉住结果：事实、策略、意图与判定。

    审批后复核与参数改写后的重审都复用这里的快照，不再读取新的策略修订；
    下一次调用重新从提供者取当前修订。

    Attributes:
        facts: 本次调用钉住的事实。
        policy: 钉住的策略文档（无显式策略时为 ``standard``）。
        intent: 首次审查提取的意图。
        verdict: 首次审查的判定。
        legacy_compat: 本次调用是否参与旧部署 flags 的兼容求值。
        enforce: 审查层是否决定实际行为（``shadow`` 为假）。
    """

    facts: PermissionFacts
    policy: PermissionPolicy
    intent: CallIntent
    verdict: PermissionVerdict
    legacy_compat: bool = False
    enforce: bool = True
