"""把实例成员池与 AbilityLibrary 翻译为能力成员端口所需的普通字典。"""

from typing import Any

from ghrah.entity.ability import (
    local_member,
    package_name,
    qualified_member,
)
from ghrah.legacy.ability.package.library import AbilityLibrary
from ghrah.legacy.ability.records import ToolRef


class AbilityMembersAdapter:
    """连接实例成员快照、能力库解析与 Core 的成员池写入口。"""

    def __init__(self, abilities: Any, library: AbilityLibrary) -> None:
        """持有 Core Ability 权威与已装配的能力库。"""
        self._abilities = abilities
        self._library = library

    def snapshot(self, agent_id: str) -> list[dict[str, Any]]:
        """读取实例成员池，归还限定成员名、目录版本和可切换版本。"""
        normalized = []
        for stored in self._abilities.instance_member_snapshot(agent_id):
            package = package_name(stored.get("namespace", ""), stored.get("name", ""))
            member = qualified_member(package, stored["member"])
            local = local_member(package, member)
            normalized.append(
                {
                    **stored,
                    "namespace": stored.get("namespace", ""),
                    "name": stored.get("name", ""),
                    "member": member,
                    "version": stored.get("version") or "",
                    "data": dict(stored.get("data", {})),
                    "axes": dict(stored.get("axes") or {}),
                    "versions": list(self._library.member_versions(package, local)),
                }
            )
        return normalized

    def state(self, ref: dict[str, str]) -> dict[str, bool] | None:
        """查询指定版本能否绑定或授予。"""
        state = self._library.state(ToolRef(**ref))
        if state is None:
            return None
        return {"bindable": bool(state.bindable), "grantable": bool(state.grantable)}

    def member(self, ref: dict[str, str]) -> dict[str, Any]:
        """读取指定版本的目录定义。"""
        return self._library.member(ToolRef(**ref))

    def problem(self, ref: dict[str, str]) -> str | None:
        """查询指定版本在 Core 的装配问题。"""
        return self._abilities.member_problem(ToolRef(**ref))

    def bindings(self, agent_id: str, ref: dict[str, str]) -> list[Any]:
        """读取指定成员当前的工具别名绑定。"""
        return list(self._abilities.bindings(agent_id, ToolRef(**ref)))

    def template_candidate(self, ref: dict[str, str]) -> dict[str, Any] | None:
        """查询一个成员能否作为模板候选。"""
        candidate = self._library.template_candidate(ToolRef(**ref))
        return dict(candidate) if candidate is not None else None

    def replace(
        self, agent_id: str, members: list[dict[str, Any]], bound: list[dict[str, str]]
    ) -> bool:
        """整表替换实例成员池并更新绑定快照。"""
        return bool(
            self._abilities.replace_instance_members(
                agent_id, members, [ToolRef(**ref) for ref in bound]
            )
        )
