"""Agent 创建时核定的初始授权和默认工具策略。"""

import hashlib
import json
from dataclasses import asdict, dataclass

from ghrah.ability.access import AbilityAccess
from ghrah.ability.binding_policy import indexed_bindings
from ghrah.ability.package.library import AbilityLibrary
from ghrah.ability.records import ToolRef
from ghrah.ability.system_entries import SYSTEM_ENTRIES
from ghrah.errors import CoreError


@dataclass(frozen=True, slots=True)
class MemberSelection:
    """一次创建选中的精确成员及可选的默认工具别名。"""

    ref: ToolRef
    kind: str
    default_binding: str | None


@dataclass(frozen=True, slots=True)
class CreationPolicy:
    """按精确引用规范排序的 Agent 创建策略。"""

    members: tuple[MemberSelection, ...]

    @classmethod
    def parse(cls, entries: list) -> CreationPolicy:
        """校验成员引用和默认别名；系统入口的规范同名别名转为自动声明。"""
        if not isinstance(entries, list) or len(entries) > 300:
            raise CoreError("INVALID_ARGUMENT", "能力快照无效")
        members = {}
        for item in entries:
            if not isinstance(item, dict) or item.keys() - {"default_binding"} != {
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
            binding = item.get("default_binding")
            if ref in SYSTEM_ENTRIES:
                if binding not in (None, ref.member):
                    raise CoreError("TOOL_UNAVAILABLE", "系统入口按有效授权自动声明")
                binding = None
            members[ref] = MemberSelection(ref, kind, binding)
        ordered = tuple(
            sorted(
                members.values(),
                key=lambda item: (item.ref.package, item.ref.version, item.ref.member),
            )
        )
        policy = cls(ordered)
        indexed_bindings(policy.bindings())
        return policy

    def bindings(self) -> tuple[tuple[str, ToolRef], ...]:
        """列出待在 Agent 创建事务内写入的工具别名。"""
        return tuple(
            (item.default_binding, item.ref)
            for item in self.members
            if item.default_binding is not None
        )

    def require_members(self, library: AbilityLibrary) -> tuple[tuple[str, str, str], ...]:
        """用当前 Core 捕获目录核对精确授予与默认声明资格。"""
        refs = []
        for selection in self.members:
            ref = selection.ref
            found = library.template_candidate(ref)
            if found is None or found["kind"] != selection.kind:
                raise CoreError("ABILITY_UNAVAILABLE", "模板中的能力成员版本或宿主已失效")
            if selection.default_binding is not None and not found["declarable"]:
                raise CoreError(
                    "TOOL_UNAVAILABLE",
                    f"默认绑定 {selection.default_binding} 的成员 "
                    f"{ref.package}@{ref.version}/{ref.member} 缺少受管工具声明",
                )
            refs.append((ref.package, ref.version, ref.member))
        return tuple(refs)

    def bind(self, access: AbilityAccess, agent_id: str) -> None:
        """把已核定的别名写入创建事务。"""
        for name, ref in self.bindings():
            access.bind_in_transaction(agent_id, name, ref, managed=True)

    def fingerprint(self, identity: list) -> str:
        """按创建参数与标准化能力策略生成幂等依据。"""
        return request_fingerprint([*identity, [asdict(item) for item in self.members]])


def request_fingerprint(value: list) -> str:
    """以稳定 JSON 表示计算创建请求摘要。"""
    return hashlib.sha256(
        json.dumps(value, ensure_ascii=False, sort_keys=True).encode()
    ).hexdigest()
