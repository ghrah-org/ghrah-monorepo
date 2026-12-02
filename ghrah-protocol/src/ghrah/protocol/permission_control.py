# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""Agent 权限策略、有效范围与试算契约。"""

from __future__ import annotations

import re
from enum import StrEnum
from typing import Any, Literal, Self

from pydantic import Field, model_validator

from ghrah.protocol.ability_tree import TreeModel


class PermissionMode(StrEnum):
    """Agent 的审批模式。"""

    NORMAL = "normal"
    READ_ONLY = "read_only"
    FULL_ACCESS = "full_access"


class PermissionEffect(StrEnum):
    """一次审查的判定。"""

    ALLOW = "allow"
    ASK = "ask"
    DENY = "deny"


class PermissionMatch(TreeModel):
    """匹配成员、工作区相对路径或命令入口，多个选择器须同时满足。"""

    member: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_.:-]+$")
    path_prefix: str | None = None
    command_prefix: str | None = Field(
        default=None, pattern=r"^[A-Za-z0-9_.-]+(?: [A-Za-z0-9_.-]+)?$"
    )

    @model_validator(mode="after")
    def validate_selectors(self) -> Self:
        """拒绝空选择器和无法跨平台解释为工作区相对路径的前缀。"""
        if self.member is None and self.path_prefix is None and self.command_prefix is None:
            raise ValueError("at least one permission selector is required")
        prefix = self.path_prefix
        if prefix is not None and (
            not prefix.strip()
            or prefix.startswith("/")
            or "\\" in prefix
            or "\0" in prefix
            or re.match(r"^[A-Za-z]:", prefix)
            or ".." in prefix.split("/")
        ):
            raise ValueError("path_prefix must be relative to the workspace without '..'")
        return self


class PermissionRule(TreeModel):
    """一条有序规则，ID 用于稳定地定位和编辑规则。"""

    id: str = Field(pattern=r"^[a-z][a-z0-9_-]{0,63}$")
    match: PermissionMatch
    effect: PermissionEffect = Field(strict=False)


class PermissionPolicy(TreeModel):
    """Agent 的审批策略，第一条命中的规则生效。"""

    mode: PermissionMode = Field(default=PermissionMode.NORMAL, strict=False)
    default: Literal["declaration", "deny"] = "declaration"
    rules: list[PermissionRule] = Field(default_factory=list)

    @model_validator(mode="after")
    def unique_rule_ids(self) -> Self:
        """同一份策略内的规则 ID 唯一。"""
        if len({rule.id for rule in self.rules}) != len(self.rules):
            raise ValueError("permission rule IDs must be unique")
        return self


class PermissionPolicyView(TreeModel):
    """已保存策略及其独立修订，重置后仍保留修订。"""

    policy: PermissionPolicy | None
    revision: int = Field(ge=0)
    updated_at: str | None = None
    updated_by: str | None = None


class PermissionGrantScopeView(TreeModel):
    """一个授权别名的已授予根及派生有效根。"""

    alias: str
    grant: list[str]
    effective: list[str]


class PermissionEffectiveView(TreeModel):
    """按可信部署包络与已保存授权派生的摘要。"""

    ceiling: list[str]
    scopes: list[PermissionGrantScopeView]
    mode: PermissionMode = Field(strict=False)
    policy_revision: int = Field(ge=0)
    ability_revision: int = Field(ge=0)


class PermissionExplainRequest(TreeModel):
    """用模型可见的工具绑定名与参数定位一次只读试算。"""

    tool_name: str = Field(pattern=r"^\S+$")
    arguments: dict[str, Any] = Field(default_factory=dict)


class PermissionExplainView(TreeModel):
    """审查器的只读判定及其依据。"""

    decision: PermissionEffect = Field(strict=False)
    reason: str
    policy_revision: int = Field(ge=0)
    matched_rule_id: str | None = None


class PermissionPresetView(TreeModel):
    """由 Core 提供的一个基本档位。"""

    id: Literal["standard", "read_only", "full_access"]
    policy: PermissionPolicy


class PermissionPresetsView(TreeModel):
    """提供给管理端的权限档位列表。"""

    presets: list[PermissionPresetView]
