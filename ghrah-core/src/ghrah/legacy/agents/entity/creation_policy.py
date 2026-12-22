"""Agent 创建时的初始能力授予策略。"""

import hashlib
import json
from collections.abc import Callable
from dataclasses import asdict, dataclass

from ghrah.legacy.ability.binding_policy import indexed_bindings
from ghrah.legacy.ability.member_bindings import derived_aliases
from ghrah.legacy.ability.package.library import AbilityLibrary
from ghrah.legacy.ability.records import ToolRef
from ghrah.legacy.errors import CoreError


@dataclass(frozen=True, slots=True)
class MemberSelection:
    """一次创建选中的精确能力成员。"""

    ref: ToolRef
    kind: str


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

    def bindings(
        self, *, completion: Callable[[ToolRef], bool] | None = None
    ) -> tuple[tuple[str, ToolRef], ...]:
        """只为选中的普通工具派生默认别名，完成入口须经发行配置核准。"""
        refs = [item.ref for item in self.members if item.kind == "operation"]
        return tuple(
            (name, ref) for ref, name in derived_aliases(refs, completion=completion).items()
        )

    def require_members(self, library: AbilityLibrary) -> None:
        """用当前 Core 捕获目录核对待授予的精确成员。"""
        for selection in self.members:
            ref = selection.ref
            found = library.template_candidate(ref)
            if found is None or found["kind"] != selection.kind:
                raise CoreError("ABILITY_UNAVAILABLE", "模板中的能力成员版本或宿主已失效")

    def fingerprint(self, identity: list) -> str:
        """按创建参数与标准化能力授予策略生成幂等依据。"""
        return request_fingerprint([*identity, [asdict(item) for item in self.members]])


def request_fingerprint(value: list) -> str:
    """以稳定 JSON 表示计算创建请求摘要。"""
    return hashlib.sha256(
        json.dumps(value, ensure_ascii=False, sort_keys=True).encode()
    ).hexdigest()
