"""实例成员池条目与绑定引用的辅助读取。"""

from collections.abc import Iterable, Mapping

from ghrah_core.legacy.ability.member_bindings import (
    bound_member_ref,
    is_member_bound,
    member_package,
)
from ghrah_core.legacy.ability.records import ToolRef, qualified_member_name
from ghrah_core.legacy.agents.service.instance_store import read_instance_members


def same_member(entry: Mapping, ref: ToolRef) -> bool:
    """判断实例成员条目是否为同一精确版本成员。"""
    return (
        member_package(entry) == ref.package
        and entry.get("version") == ref.version
        and entry.get("member") == qualified_member_name(ref.package, ref.member)
    )


class MemberAccessMixin:
    """按需从唯一实例成员池读取授权与工具别名。"""

    def _raw_members(self, agent_id: str) -> list[dict]:
        return read_instance_members(self._db, agent_id) or []

    def _bound_entries(self, agent_id: str) -> list[dict]:
        return [entry for entry in self._raw_members(agent_id) if is_member_bound(entry)]

    def _bound_refs(self, agent_id: str) -> list[ToolRef]:
        return [bound_member_ref(entry) for entry in self._bound_entries(agent_id)]

    def _new_entry(self, ref: ToolRef, *, src: str) -> dict:
        namespace, separator, name = ref.package.rpartition(".")
        if not separator:
            namespace, name = ref.package, ""
        component = self.component_tools.version(ref.package, ref.version)
        skill = self.skill_available(ref) or bool(
            component and component.definition and ref.member in component.definition.skills
        )
        axes: dict = {"visible": True, "bind": False}
        if src == "admin":
            axes["grant_source"] = "admin"
        return {
            "namespace": namespace,
            "name": name,
            "member": qualified_member_name(ref.package, ref.member),
            "type": "skill" if skill else "operation",
            "version": ref.version,
            "ability_type": "kernel",
            "data": {},
            "axes": axes,
        }

    def member_problem(self, ref: ToolRef) -> str | None:
        """报告已绑定成员在当下可执行性与技能内容上的缺失原因。"""
        if ref in self._skills or ref in self._conversations or ref.member == "conversation":
            return None
        component = self.component_tools.version(ref.package, ref.version)
        if component and component.definition and ref.member in component.definition.skills:
            return "技能实现未装配"
        if self.catalog.tool_spec(ref) is None:
            return "能力定义不存在"
        if not self.executor_registered(ref):
            return "可执行实现未装配"
        return None

    def _validate_bound_entries(self, entries: Iterable[dict]) -> tuple[ToolRef, ...]:
        refs = [bound_member_ref(entry) for entry in entries]
        return tuple(sorted(set(refs), key=lambda item: (item.package, item.version, item.member)))
