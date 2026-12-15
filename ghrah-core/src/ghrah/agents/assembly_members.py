# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""Agent 装配成员：身份、可见/绑定轴与类型专属数据的唯一表示。

从旧版 ``Member`` 数据实体移植。成员有两种形态：

- **引用态**：只记录「哪个包的哪个成员、什么类型、什么轴」，``data`` 为空；
- **定义态**：``data`` 携带完整定义（schema、路径、执行方式等），由 Core 在
  创建事务内从能力目录解析。

创建 Agent 时调用方只声明引用态成员，Core 解析目录后把定义态成员与轴一起
写入快照；运行期按快照重建授权与默认绑定。两条轴的含义与旧版一致：

- ``visible``：能否被发现（``search_tools`` / 目录可见）；
- ``bind``：是否绑定进模型上下文（工具 schema 常驻）。

两轴彼此独立，``visible=true, bind=false`` 表示可发现但按需绑定。
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal

from ghrah.errors import CoreError

if TYPE_CHECKING:
    from ghrah.ability.records import ToolRef

__all__ = [
    "ABILITY_TYPES",
    "MEMBER_TYPES",
    "AssemblyMember",
    "MemberAxes",
    "MemberError",
]

MemberType = Literal["operation", "skill", "mcp"]
AbilityType = Literal["kernel", "external"]

MEMBER_TYPES: frozenset[str] = frozenset({"operation", "skill", "mcp"})
ABILITY_TYPES: frozenset[str] = frozenset({"kernel", "external"})

_IDENTITY = re.compile(r"^[a-z][a-z0-9_-]*$")
_OPERATION_KEY = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
_SKILL_KEY = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
_SEMVER = re.compile(r"^(0|[1-9][0-9]{0,8})\.(0|[1-9][0-9]{0,8})\.(0|[1-9][0-9]{0,8})$")

_ENVELOPE_KEYS = frozenset(
    {"namespace", "name", "member", "type", "version", "ability_type", "axes", "data", "binding"}
)
_ALIAS_KEYS = frozenset({"package", "kind", "default_binding"})
_AXES_KEYS = frozenset({"visible", "bind", "available"})

_REQUIRED_DATA: dict[str, tuple[str, ...]] = {
    "operation": ("title", "description", "input_schema", "output_schema"),
    "skill": ("title", "description", "path", "media_type"),
    "mcp": ("title", "description", "server", "tool", "input_schema", "output_schema"),
}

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
        {"title", "description", "path", "media_type", "tags", "assets", "references", "scripts"}
    ),
    "mcp": frozenset(
        {
            "title",
            "description",
            "server",
            "tool",
            "input_schema",
            "output_schema",
            "read_only",
            "tags",
            "effects",
            "permissions",
            "resources",
            "execution",
            "expose",
        }
    ),
}


class MemberError(CoreError):
    """成员记录不合法；错误码统一为 ``INVALID_ARGUMENT``。"""

    def __init__(self, message: str) -> None:
        super().__init__("INVALID_ARGUMENT", message)


@dataclass(frozen=True, slots=True)
class MemberAxes:
    """成员的两条轴：模型可见、绑定为工具。"""

    visible: bool = True
    bind: bool = True

    def __post_init__(self) -> None:
        if not isinstance(self.visible, bool) or not isinstance(self.bind, bool):
            raise MemberError("axes.visible / axes.bind 必须是布尔值")

    @classmethod
    def from_wire(cls, raw: Any) -> MemberAxes:
        """从 wire 形状解析；兼容历史字段 ``available``。"""
        if raw is None:
            return cls()
        if not isinstance(raw, Mapping):
            raise MemberError("axes 必须是映射")
        unknown = set(raw) - _AXES_KEYS
        if unknown:
            raise MemberError(f"axes 含未知字段 {sorted(unknown)}")
        visible = raw.get("visible", True)
        bind = raw.get("bind", raw.get("available", True))
        if not isinstance(visible, bool) or not isinstance(bind, bool):
            raise MemberError("axes.visible / axes.bind 必须是布尔值")
        return cls(visible=visible, bind=bind)

    def to_wire(self) -> dict[str, bool]:
        """输出 wire 形状。"""
        return {"visible": self.visible, "bind": self.bind}

    def with_bind(self, bind: bool) -> MemberAxes:
        """换绑定轴，返回新轴；可见性与绑定互不影响。"""
        return MemberAxes(visible=self.visible, bind=bool(bind))


@dataclass(frozen=True, slots=True)
class AssemblyMember:
    """一个装配成员的完整记录（身份 + 类型 + 轴 + 类型专属数据）。

    Args:
        namespace: 包命名空间（``^[a-z][a-z0-9_-]*$``）。
        name: 包名；与命名空间相同时退化槽使用同名。
        member: 成员全名 ``<namespace>.<name>.<key>``（退化包允许 ``<package>.<key>``）。
        type: 成员类型。
        version: 包版本（三段式 SemVer）；目录按「包 + 版本 + 成员」寻址。
        ability_type: 所属包类型。
        axes: 可见/绑定轴。
        data: 类型专属数据；为空表示引用态。
        binding: 绑定到工具表的别名；为空时使用成员键。

    Raises:
        MemberError: 任一跨字段约束不成立。
    """

    namespace: str
    name: str
    member: str
    type: MemberType = "operation"
    version: str | None = None
    ability_type: AbilityType = "external"
    axes: MemberAxes = field(default_factory=MemberAxes)
    data: Mapping[str, Any] = field(default_factory=dict)
    binding: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.type, str) or self.type not in MEMBER_TYPES:
            raise MemberError(f"成员类型非法: {self.type!r}")
        if not isinstance(self.ability_type, str) or self.ability_type not in ABILITY_TYPES:
            raise MemberError(f"成员包类型非法: {self.ability_type!r}")
        if not isinstance(self.namespace, str) or not _IDENTITY.fullmatch(self.namespace):
            raise MemberError(f"包命名空间非法: {self.namespace!r}")
        if not isinstance(self.name, str) or not _IDENTITY.fullmatch(self.name):
            raise MemberError(f"包名非法: {self.name!r}")
        if not isinstance(self.member, str):
            raise MemberError("成员全名必须是字符串")
        pattern = _SKILL_KEY if self.type == "skill" else _OPERATION_KEY
        if not pattern.fullmatch(self.key):
            raise MemberError(f"成员键非法: {self.key!r}")
        canonical = f"{self.namespace}.{self.name}.{self.key}"
        legacy = f"{self.package}.{self.key}"
        if self.member not in {canonical, legacy, self.key}:
            raise MemberError(
                f"成员全名必须是 {canonical!r}（或退化形式 {legacy!r} 或裸成员键 {self.key!r}）"
            )
        if not isinstance(self.version, str) or not _SEMVER.fullmatch(self.version):
            raise MemberError(f"成员版本必须是三段式 SemVer: {self.version!r}")
        if not isinstance(self.axes, MemberAxes):
            raise MemberError("成员轴必须是 MemberAxes")
        if self.binding is not None:
            if not isinstance(self.binding, str):
                raise MemberError("binding 必须是字符串")
            if self.type == "skill":
                raise MemberError("技能成员不支持绑定别名")
            if not _OPERATION_KEY.fullmatch(self.binding):
                raise MemberError(f"绑定别名非法: {self.binding!r}")
            if not self.axes.bind:
                raise MemberError("未启用绑定的成员不能声明绑定别名")
        if not isinstance(self.data, Mapping):
            raise MemberError("成员数据必须是映射")
        if not self.data:
            return
        missing = [item for item in _REQUIRED_DATA[self.type] if item not in self.data]
        if missing:
            raise MemberError(f"{self.type} 成员缺少数据字段 {missing}")
        unknown = set(self.data) - _ALLOWED_DATA[self.type]
        if unknown:
            raise MemberError(f"{self.type} 成员含未知数据字段 {sorted(unknown)}")
        if (
            self.type == "mcp"
            and "read_only" in self.data
            and not isinstance(self.data["read_only"], bool)
        ):
            raise MemberError("mcp 成员的 read_only 必须是布尔值")

    @property
    def is_definition(self) -> bool:
        """是否携带完整类型数据。"""
        return bool(self.data)

    @property
    def key(self) -> str:
        """成员键（全名的最后一段）。"""
        return self.member.rsplit(".", 1)[-1]

    @property
    def package(self) -> str:
        """目录中的包名；退化包只有一段。"""
        return self.namespace if self.name == self.namespace else f"{self.namespace}.{self.name}"

    @property
    def ref(self) -> ToolRef:
        """授权与绑定使用的精确引用。

        ``ghrah.ability.records`` 反向依赖 Agent 目录，故在此延迟导入。
        """
        from ghrah.ability.records import ToolRef as _ToolRef

        return _ToolRef(self.package, self.version, self.key)

    @classmethod
    def from_wire(cls, raw: Any) -> AssemblyMember:
        """从 wire 形状解析；``package``/``kind`` 是允许的简写别名。"""
        if not isinstance(raw, Mapping):
            raise MemberError("成员必须是映射")
        unknown = set(raw) - _ENVELOPE_KEYS - _ALIAS_KEYS
        if unknown:
            raise MemberError(f"成员含未知字段 {sorted(unknown)}")
        package = raw.get("package")
        if package is not None:
            if not isinstance(package, str) or not package:
                raise MemberError("package 必须是非空字符串")
            parts = package.split(".")
            if len(parts) == 1:
                namespace = name = package
            elif len(parts) == 2:
                namespace, name = parts
            else:
                raise MemberError(f"package 段数非法: {package!r}")
        else:
            namespace = raw.get("namespace")
            name = raw.get("name")
            if not isinstance(namespace, str) or not isinstance(name, str):
                raise MemberError("成员必须给出 namespace/name 或 package")
        member_type = raw.get("type", raw.get("kind", "operation"))
        version = raw.get("version")
        ability_type = raw.get("ability_type", "external")
        binding = raw.get("binding", raw.get("default_binding"))
        data = raw.get("data", {})
        if not isinstance(data, Mapping):
            raise MemberError("data 必须是映射")
        return cls(
            namespace=namespace,
            name=name,
            member=raw.get("member", ""),
            type=member_type,
            version=version,
            ability_type=ability_type,
            axes=MemberAxes.from_wire(raw.get("axes")),
            data=dict(data),
            binding=binding,
        )

    def to_wire(self) -> dict[str, Any]:
        """输出 wire 形状（定义态与引用态共用）。"""
        wire = {
            "namespace": self.namespace,
            "name": self.name,
            "member": self.member,
            "type": self.type,
            "version": self.version,
            "ability_type": self.ability_type,
            "axes": self.axes.to_wire(),
            "data": dict(self.data),
        }
        if self.binding is not None:
            wire["binding"] = self.binding
        return wire

    def with_data(self, data: Mapping[str, Any]) -> AssemblyMember:
        """用目录解析出的定义替换数据，保留身份与轴。"""
        return AssemblyMember(
            namespace=self.namespace,
            name=self.name,
            member=self.member,
            type=self.type,
            version=self.version,
            ability_type=self.ability_type,
            axes=self.axes,
            data=dict(data),
            binding=self.binding,
        )


def parse_members(entries: Iterable[Mapping[str, Any]] | None) -> tuple[AssemblyMember, ...]:
    """解析创建请求中的成员列表，拒绝重复与无效引用。"""
    if entries is None:
        return ()
    if not isinstance(entries, (list, tuple)) or len(entries) > 300:
        raise MemberError("成员列表无效或超过 300 项")
    members: dict[tuple[str, str, str], AssemblyMember] = {}
    for raw in entries:
        member = AssemblyMember.from_wire(raw)
        key = (member.package, member.version or "", member.key)
        if key in members:
            raise MemberError(f"成员重复: {member.member}")
        members[key] = member
    return tuple(
        sorted(members.values(), key=lambda item: (item.package, item.version or "", item.key))
    )
