# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""归一后的 Ability 成员定义及清单序列化。"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Literal

__all__ = [
    "ABILITY_TYPES",
    "MEMBER_TYPES",
    "AbilityType",
    "Member",
    "MemberError",
    "MemberType",
]

MemberType = Literal["operation", "skill"]
"""成员类型；决定装载模式。"""

AbilityType = Literal["kernel", "external"]
"""所属包类型；决定 ``version`` 语义与 ``data.path`` 的解析根。"""

MEMBER_TYPES: frozenset[str] = frozenset({"operation", "skill"})
ABILITY_TYPES: frozenset[str] = frozenset({"kernel", "external"})

_IDENTITY_PATTERN = re.compile(r"^[a-z][a-z0-9_-]*$")
_OPERATION_KEY_PATTERN = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
_SKILL_KEY_PATTERN = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
_SEMVER_PATTERN = re.compile(r"^(0|[1-9][0-9]{0,8})\.(0|[1-9][0-9]{0,8})\.(0|[1-9][0-9]{0,8})$")

_ENVELOPE_KEYS: frozenset[str] = frozenset(
    {"namespace", "name", "member", "type", "version", "ability_type", "data"}
)

_REQUIRED_DATA: dict[str, tuple[str, ...]] = {
    "operation": ("title", "description", "input_schema", "output_schema", "execution"),
    "skill": ("title", "description", "path", "media_type"),
}
"""按 ``type`` 的 ``data`` 必填键：缺任一项即拒绝，不做隐式补默认。"""

_ALLOWED_DATA: dict[str, frozenset[str]] = {
    "operation": frozenset(
        {
            "title",
            "description",
            "path",
            "mcp",
            "input_schema",
            "output_schema",
            "tags",
            "effects",
            "permissions",
            "resources",
            "execution",
            "expose",
        }
    ),
    "skill": frozenset(
        {
            "title",
            "description",
            "path",
            "media_type",
            "tags",
            "assets",
            "references",
            "scripts",
        }
    ),
}
"""按 ``type`` 的 ``data`` 允许键：未知键一律拒绝（与契约 ``extra="forbid"`` 同口径）。"""


class MemberError(ValueError):
    """成员记录不合法；``message`` 面向作者，可直接展示。"""


@dataclass(frozen=True, slots=True)
class Member:
    """一个成员的完整记录（身份、类型及类型专属数据）。

    Args:
        namespace: 包命名空间（``^[a-z][a-z0-9_-]*$``）。
        name: 包名；等价命名空间时退化槽使用同名。
        member: 成员全名 ``<package>.<key>``。
        type: 成员类型。
        version: 包版本；``kernel`` 恒为 ``None``。
        ability_type: 所属包类型。
        data: 类型专属数据（构造期按 ``type`` 校验必填键）。

    Raises:
        MemberError: 任一跨字段约束不成立。
    """

    namespace: str
    name: str
    member: str
    type: MemberType
    version: str | None
    ability_type: AbilityType
    data: Mapping[str, Any]

    def __post_init__(self) -> None:
        if self.type not in MEMBER_TYPES:
            raise MemberError(f"member.type 非法: {self.type!r}")
        if self.ability_type not in ABILITY_TYPES:
            raise MemberError(f"member.ability_type 非法: {self.ability_type!r}")
        if not _IDENTITY_PATTERN.fullmatch(self.namespace):
            raise MemberError(f"member.namespace 非法: {self.namespace!r}")
        if not _IDENTITY_PATTERN.fullmatch(self.name):
            raise MemberError(f"member.name 非法: {self.name!r}")
        key = self.key
        pattern = _SKILL_KEY_PATTERN if self.type == "skill" else _OPERATION_KEY_PATTERN
        if not pattern.fullmatch(key):
            raise MemberError(f"成员键非法: {key!r}（member={self.member!r}）")
        package = self.package_full_name
        parts = self.member.split(".")
        # 规范形态是 ``<namespace>.<ability_name>.<member_name>``；退化包
        # （name == namespace）的历史记录是 ``<package>.<key>``，继续接受，
        # 存量快照不必迁移即可读取。
        canonical = f"{self.namespace}.{self.name}.{key}"
        legacy = f"{package}.{key}"
        if self.member not in {canonical, legacy}:
            raise MemberError(
                f"member 必须是 <namespace>.<ability_name>.<member_name>"
                f"（= {canonical!r}），当前是 {self.member!r}"
            )
        if len(parts) not in {2, 3}:
            raise MemberError(f"member 段数非法: {self.member!r}")
        if self.ability_type == "kernel":
            if self.version is not None:
                raise MemberError("ability_type=kernel 时 version 必须为 null（内置件没有版本层）")
        elif not isinstance(self.version, str) or not _SEMVER_PATTERN.fullmatch(self.version):
            raise MemberError(
                f"ability_type=external 时 version 必须是 SemVer core 三段: {self.version!r}"
            )
        if not isinstance(self.data, Mapping):
            raise MemberError("member.data 必须是映射")
        missing = [name for name in _REQUIRED_DATA[self.type] if name not in self.data]
        if missing:
            raise MemberError(f"{self.type} 成员缺少 data 必填键 {missing}")
        unknown = set(self.data) - _ALLOWED_DATA[self.type]
        if unknown:
            raise MemberError(f"{self.type} 成员的 data 含未知键 {sorted(unknown)}")
        if self.type == "operation" and (("path" in self.data) == ("mcp" in self.data)):
            raise MemberError("Operation 必须声明 data.path 或 data.mcp 其中之一")
        if "mcp" in self.data:
            mcp = self.data["mcp"]
            if (
                not isinstance(mcp, Mapping)
                or set(mcp) - {"server", "tool", "read_only"}
                or any(
                    not isinstance(mcp.get(key), str) or not mcp[key] for key in ("server", "tool")
                )
                or type(mcp.get("read_only", False)) is not bool
            ):
                raise MemberError("data.mcp 必须声明 server、tool 及可选的布尔型 read_only")

    @property
    def key(self) -> str:
        """成员键（``member`` 的最后一段）。"""
        return self.member.rsplit(".", 1)[-1]

    @property
    def package_full_name(self) -> str:
        """包全名；``name`` 等于 ``namespace`` 时退化为单段（与安装槽同口径）。"""
        return self.namespace if self.name == self.namespace else f"{self.namespace}.{self.name}"

    def logical_prefix(self) -> str:
        """``data.path`` 的包前缀（相对 ability 根）。

        Returns:
            ``kernel`` 为 ``<ns>/<name>/``；``external`` 为 ``<ns>/<name>/<version>/``。
        """
        if self.ability_type == "kernel":
            return f"{self.namespace}/{self.name}/"
        return f"{self.namespace}/{self.name}/{self.version}/"

    def package_relative_path(self) -> str:
        """把 ``data.path`` 剥成**包内**相对路径。

        Returns:
            包根相对路径，例如 ``operations/render.py``。

        Raises:
            MemberError: ``path`` 不在本成员的包前缀下。
        """
        path = self.data.get("path")
        if not isinstance(path, str) or not path:
            raise MemberError(f"{self.member}: data.path 必须是非空字符串")
        prefix = self.logical_prefix()
        if not path.startswith(prefix):
            raise MemberError(
                f"{self.member}: data.path 必须是以 {prefix!r} 开头的 ability 根相对路径，"
                f"当前是 {path!r}"
            )
        return path[len(prefix) :]

    def to_wire(self) -> dict[str, Any]:
        """输出 wire 形状（``ability.yaml`` 列表项 / JSON 记录）。"""
        return {
            "namespace": self.namespace,
            "name": self.name,
            "member": self.member,
            "type": self.type,
            "version": self.version,
            "ability_type": self.ability_type,
            "data": dict(self.data),
        }

    @classmethod
    def from_wire(cls, raw: Any, *, source: str = "member") -> Member:
        """从 wire 形状解析并校验。

        Args:
            raw: 一条成员记录（映射）。
            source: 报错前缀（通常是包定位串）。

        Returns:
            已校验的成员记录。

        Raises:
            MemberError: 未知字段、缺字段或跨字段约束不成立。
        """
        if not isinstance(raw, Mapping):
            raise MemberError(f"{source}: 成员记录必须是映射")
        unknown = set(raw) - _ENVELOPE_KEYS
        if unknown:
            raise MemberError(f"{source}: 成员未知字段 {sorted(unknown)}")
        missing = [
            name
            for name in ("namespace", "name", "member", "type", "ability_type", "data")
            if name not in raw
        ]
        if missing:
            raise MemberError(f"{source}: 成员缺少必填字段 {missing}")
        data = raw["data"]
        if not isinstance(data, Mapping):
            raise MemberError(f"{source}: 成员 data 必须是映射")
        return cls(
            namespace=raw["namespace"],
            name=raw["name"],
            member=raw["member"],
            type=raw["type"],
            version=raw.get("version"),
            ability_type=raw["ability_type"],
            data=dict(data),
        )
