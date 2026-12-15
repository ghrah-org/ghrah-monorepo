"""解析装配创建请求中的成员引用；持久化实体来自 Ability 原始 Member。"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from ghrah.ability.package.member import Member, MemberError

if TYPE_CHECKING:
    from ghrah.ability.records import ToolRef

__all__ = ["AssemblyEntry", "AssemblyRef", "MemberError", "parse_members"]


@dataclass(frozen=True, slots=True)
class AssemblyEntry:
    """快照中的完整 Member 定义及其创建时选定的精确引用。"""

    member: Member
    ref: ToolRef


@dataclass(frozen=True, slots=True)
class AssemblyRef:
    """创建请求中定位一个精确 Ability 成员的引用。"""

    package: str
    version: str
    member: str
    kind: str | None = None

    @property
    def ref(self) -> tuple[str, str, str]:
        """返回 Core ToolRef 的三元组形态。"""
        return self.package, self.version, self.member


def _text(raw: Mapping[str, Any], key: str) -> str:
    value = raw.get(key)
    if not isinstance(value, str) or not value:
        raise MemberError(f"装配成员字段 {key} 必须是非空字符串")
    return value


def parse_members(entries: Iterable[Mapping[str, Any]] | None) -> tuple[AssemblyRef, ...]:
    """校验创建请求只含精确成员引用，并拒绝重复或已移除的装配轴。

    Args:
        entries: 前端选择的成员引用列表，每项包含 package、version、member 及可选 type。

    Returns:
        保持输入顺序的成员引用。

    Raises:
        MemberError: 字段无效、为空、重复或携带 axes、binding、default_binding。
    """
    if entries is None:
        raise MemberError("装配成员列表不能为空")
    out: list[AssemblyRef] = []
    seen: set[tuple[str, str, str]] = set()
    for raw in entries:
        if not isinstance(raw, Mapping):
            raise MemberError("装配成员必须是映射")
        forbidden = set(raw) & {"axes", "binding", "default_binding"}
        if forbidden:
            raise MemberError(f"装配成员不接受额外约束: {sorted(forbidden)}")
        package, version, member = (_text(raw, key) for key in ("package", "version", "member"))
        if member.startswith(f"{package}."):
            member = member.removeprefix(f"{package}.")
        elif "." in member:
            raise MemberError("装配成员的 member 必须属于指定的 package")
        kind = raw.get("type", raw.get("kind"))
        if kind is not None and kind not in ("operation", "skill", "mcp"):
            raise MemberError("装配成员类型必须是 operation、mcp 或 skill")
        if kind == "mcp":
            kind = "operation"
        ref = (package, version, member)
        if ref in seen:
            raise MemberError(f"装配成员重复: {member}")
        seen.add(ref)
        out.append(AssemblyRef(package, version, member, kind))
    if not out:
        raise MemberError("装配成员不能为空")
    return tuple(out)
