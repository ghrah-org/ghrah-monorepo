"""Agent 创建时的初始能力授予策略。"""

import hashlib
import json
import re
from dataclasses import asdict, dataclass
from typing import TYPE_CHECKING

from ghrah_core.legacy.ability.binding_policy import indexed_bindings, validate_alias
from ghrah_core.legacy.ability.records import ToolRef
from ghrah_core.legacy.ability.system_entries import SYSTEM_ENTRIES
from ghrah_core.legacy.errors import CoreError

if TYPE_CHECKING:
    from ghrah_core.legacy.ability.access import AbilityAccess
    from ghrah_core.legacy.ability.package.library import AbilityLibrary


@dataclass(frozen=True, slots=True)
class MemberSelection:
    """一次创建选中的精确能力成员。"""

    ref: ToolRef
    kind: str

    @property
    def default_binding(self) -> str | None:
        """返回普通工具成员创建时自动绑定的默认名称。"""
        if (
            self.kind != "operation"
            or self.ref in SYSTEM_ENTRIES
            or self.ref.member == "conversation"
        ):
            return None
        return self.ref.member.rsplit(".", 1)[-1]


@dataclass(frozen=True, slots=True)
class CreationPolicy:
    """按精确引用规范排序的 Agent 创建策略。"""

    members: tuple[MemberSelection, ...]

    @classmethod
    def parse(cls, entries: list, *, validate_bindings: bool = True) -> CreationPolicy:
        """校验成员引用，并按需检查自动默认工具名之间的冲突。"""
        if not isinstance(entries, list) or len(entries) > 300:
            raise CoreError("INVALID_ARGUMENT", "能力快照无效")
        members = {}
        for item in entries:
            if not isinstance(item, dict) or item.keys() != {
                "package",
                "version",
                "member",
                "kind",
            }:
                raise CoreError("INVALID_ARGUMENT", "能力成员引用无效")
            ref = ToolRef(item["package"], item["version"], item["member"])
            kind = item["kind"]
            if kind not in ("operation", "skill", "mcp"):
                raise CoreError("INVALID_ARGUMENT", "能力成员类型无效")
            if ref in members:
                raise CoreError("INVALID_ARGUMENT", "能力成员引用重复")
            if kind == "mcp":
                kind = "operation"
            members[ref] = MemberSelection(ref, kind)
        policy = cls(
            tuple(
                sorted(
                    members.values(),
                    key=lambda item: (
                        item.ref.package,
                        item.ref.version,
                        item.ref.member,
                    ),
                )
            )
        )
        if validate_bindings:
            indexed_bindings(policy.bindings())
        return policy

    def tool_refs(self) -> tuple[ToolRef, ...]:
        """返回规范排序后的成员引用。"""
        return tuple(item.ref for item in self.members)

    def bindings(self) -> tuple[tuple[str, ToolRef], ...]:
        """返回选中普通工具成员自动派生的、互不冲突的默认绑定。"""
        result: list[tuple[str, ToolRef]] = []
        used: set[str] = set()
        for item in self.members:
            preferred = item.default_binding
            if preferred is None:
                continue
            ref = item.ref
            candidates = [preferred]
            qualified = re.sub(r"[^A-Za-z0-9_-]", "_", f"{ref.package}_{ref.member}").strip("_-")
            if not qualified:
                qualified = "tool"
            if len(qualified) > 64:
                digest = hashlib.sha1(qualified.encode()).hexdigest()[:8]
                qualified = f"{qualified[:55]}_{digest}"
            candidates.append(qualified)
            chosen = None
            for base in candidates:
                suffix = 1
                while True:
                    name = base if suffix == 1 else f"{base[:60]}_{suffix}"
                    if name not in used:
                        try:
                            validate_alias(name, ref)
                        except CoreError:
                            pass
                        else:
                            chosen = name
                            break
                    suffix += 1
                    if suffix > len(self.members) + 1:
                        break
                if chosen is not None:
                    break
            if chosen is None:
                raise CoreError("TOOL_NAME_CONFLICT", "无法为选中工具派生默认绑定名")
            used.add(chosen)
            result.append((chosen, ref))
        return tuple(result)

    def bind(self, access: AbilityAccess, agent_id: str) -> None:
        """在创建事务中绑定全部可持久化的选中工具。"""
        for name, ref in self.bindings():
            access.bind_in_transaction(
                agent_id,
                name,
                ref,
                managed=True,
                agent_default=True,
            )

    def require_members(self, library: AbilityLibrary) -> tuple[tuple[str, str, str], ...]:
        """用当前 Core 捕获目录核对待授予的精确成员。"""
        refs = []
        for selection in self.members:
            ref = selection.ref
            found = library.template_candidate(ref)
            if found is None or found["kind"] != selection.kind:
                raise CoreError("ABILITY_UNAVAILABLE", "模板中的能力成员版本或宿主已失效")
            refs.append((ref.package, ref.version, ref.member))
        return tuple(refs)

    def fingerprint(self, identity: list) -> str:
        """按创建参数与标准化能力授予策略生成幂等依据。"""
        return request_fingerprint([*identity, [asdict(item) for item in self.members]])


def request_fingerprint(value: list) -> str:
    """以稳定 JSON 表示计算创建请求摘要。"""
    return hashlib.sha256(
        json.dumps(value, ensure_ascii=False, sort_keys=True).encode()
    ).hexdigest()
