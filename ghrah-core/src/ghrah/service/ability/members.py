"""实例成员池应用服务：版本投影、整表校验与工具别名维护。"""

from dataclasses import asdict
from typing import Any
from uuid import uuid4

from ghrah.entity import ActionOutcome
from ghrah.entity.ability import (
    MEMBER_KEYS,
    local_member,
    package_name,
    qualified_member,
)
from ghrah.legacy.ability.member_bindings import derived_aliases
from ghrah.legacy.ability.records import ToolRef
from ghrah.legacy.errors import CoreError
from ghrah.legacy.validation import identifier
from ghrah.ports.ability import InstanceMembersPort

MAX_MEMBERS = 300
MISSING_VERSION = "缺少有效版本，无法解析绑定成员"


def _ref(value: Any) -> dict[str, str]:
    """校验成员引用只含包、版本和成员三个字符串标识。"""
    if not isinstance(value, dict) or value.keys() != {"package", "version", "member"}:
        raise CoreError("INVALID_ARGUMENT", "能力成员必须包含包、版本与成员标识")
    if not all(isinstance(value[key], str) for key in ("package", "version", "member")):
        raise CoreError("INVALID_ARGUMENT", "能力成员必须包含包、版本与成员标识")
    return {key: value[key] for key in ("package", "version", "member")}


def _outcome(value: dict[str, Any], changed: bool = False) -> ActionOutcome:
    """把写操作标记转换为路由层可传递的效果信封。"""
    return ActionOutcome(value, "EFFECT_OCCURRED" if changed else "NO_EFFECT")


class InstanceMembersService:
    """维护实例成员池的展示投影与整表替换；不直接访问数据库或目录对象。"""

    def __init__(self, members: InstanceMembersPort) -> None:
        """注入实例成员端口。"""
        self._members = members

    def snapshot(self, agent_id: str) -> list[dict[str, Any]]:
        """为同一实例上的局部修改读取成员快照。"""
        return self._members.snapshot(agent_id)

    def list_members(self, agent_id: str) -> ActionOutcome:
        """列出实例成员池的可见与绑定状态，以及可切换的版本。"""
        identifier(agent_id, "Agent 标识")
        items = []
        for stored in self._members.snapshot(agent_id):
            package = package_name(stored.get("namespace", ""), stored.get("name", ""))
            member = qualified_member(package, stored["member"])
            local = local_member(package, member)
            version = stored.get("version") or ""
            ref = {"package": package, "version": version, "member": local}
            state = self._members.state(ref) if version else None
            try:
                definition = self._members.member(ref)
            except CoreError:
                definition = None
            problem = self._members.problem(ref) if version else MISSING_VERSION
            axes = stored.get("axes") or {}
            bind = bool(axes.get("bind"))
            items.append(
                {
                    "ref": {**ref, "member": member},
                    "description": (
                        definition.get("description", "")
                        if definition is not None
                        else str(stored.get("data", {}).get("description", ""))
                    ),
                    "kind": stored["type"],
                    "visible": bool(axes.get("visible", True)),
                    "bind": bind,
                    "allowed": bind,
                    "bindable": bool(state and state.get("bindable")),
                    "grantable": bool(state and state.get("grantable")),
                    "available": bool(
                        definition is not None
                        and problem is None
                        and self._members.template_candidate(ref)
                    ),
                    "problem": problem,
                    "bindings": stored["bindings"],
                    "versions": list(stored.get("versions", [])),
                }
            )
        return _outcome({"items": items, "next_cursor": None})

    def update_members(self, agent_id: str, members: list[Any]) -> ActionOutcome:
        """以完整成员列表保存实例版本、可见性与绑定状态。"""
        identifier(agent_id, "Agent 标识")
        if not isinstance(members, list) or len(members) > MAX_MEMBERS:
            raise CoreError("INVALID_ARGUMENT", "实例成员列表无效")
        previous = {
            (
                package_name(item.get("namespace", ""), item.get("name", "")),
                item["member"],
            ): item
            for item in self._members.snapshot(agent_id)
        }
        pending: dict[ToolRef, dict[str, Any]] = {}
        desired: list[dict[str, Any]] = []
        seen: set[tuple[str, str]] = set()
        for item in members:
            if (
                not isinstance(item, dict)
                or item.keys() != {"ref", "visible", "bind"}
                or type(item["visible"]) is not bool
                or type(item["bind"]) is not bool
            ):
                raise CoreError("INVALID_ARGUMENT", "实例成员项无效")
            requested = _ref(item["ref"])
            package = requested["package"]
            ref = {
                "package": package,
                "version": requested["version"],
                "member": local_member(package, requested["member"]),
            }
            visible, bind = item["visible"], item["bind"]
            if bind and not visible:
                raise CoreError("INVALID_ARGUMENT", "已绑定成员必须可见")
            key = (package, qualified_member(package, requested["member"]))
            if key in seen:
                raise CoreError("INVALID_ARGUMENT", "同一成员只能选择一个版本")
            seen.add(key)
            old = previous.get(key)
            old_ref = (
                {
                    "package": package,
                    "version": old["version"],
                    "member": local_member(package, old["member"]),
                }
                if old is not None and old["version"]
                else None
            )
            if old_ref != ref:
                if self._members.template_candidate(ref) is None:
                    raise CoreError("ABILITY_UNAVAILABLE", "指定能力成员版本当前不可用")
                definition = self._members.member(ref)
                entry = {name: definition[name] for name in MEMBER_KEYS}
                entry["version"] = ref["version"]
                entry["data"] = dict(entry["data"])
                mcp = entry["data"].pop("mcp", None)
                if mcp is not None:
                    entry["type"] = "mcp"
                    entry["data"].update(server=mcp["server"], tool=mcp["tool"])
                    if mcp.get("read_only"):
                        entry["data"]["read_only"] = True
            else:
                assert old is not None
                entry = {name: old[name] for name in MEMBER_KEYS}
            axes: dict[str, Any] = {"visible": visible, "bind": bind}
            old_axes = old.get("axes", {}) if old else {}
            if bind and old_ref == ref and old_axes.get("bind"):
                axes = {**old_axes, **axes}
            elif bind and entry["type"] != "skill":
                pending[ToolRef(**ref)] = axes
            entry["axes"] = axes
            desired.append(entry)
        desired.sort(
            key=lambda item: (item["namespace"], item["name"], item["version"], item["member"])
        )
        reserved = {name for item in desired for name in item["axes"].get("tools", {})}
        aliases = derived_aliases(
            list(pending), reserved=reserved, completion=self._members.permits_turn_completion
        )
        for reference, name in aliases.items():
            pending[reference]["tools"] = {name: {"id": uuid4().hex, "default": True}}
        bound = []
        for item in desired:
            if not item["axes"]["bind"]:
                continue
            package = package_name(item["namespace"], item["name"])
            bound.append(
                {
                    "package": package,
                    "version": item["version"],
                    "member": local_member(package, item["member"]),
                }
            )
        changed = self._members.replace(agent_id, desired, bound)
        return _outcome({"changed": changed}, changed)

    def set_member_bound(self, *, agent_id: str, ref: dict, bind: bool) -> ActionOutcome:
        """按实例成员池语义切换单个成员的绑定即授权状态。"""
        identifier(agent_id, "Agent 标识")
        requested = ToolRef(**_ref(ref))
        package = requested.package
        tool = ToolRef(package, requested.version, local_member(package, requested.member))
        entries = self._members.snapshot(agent_id)
        members, found = [], False
        for entry in entries:
            package = package_name(entry["namespace"], entry["name"])
            local = local_member(package, entry["member"])
            current = ToolRef(package, entry["version"], local)
            if (package, local) == (tool.package, tool.member):
                if bind and current != tool:
                    raise CoreError("ABILITY_VERSION_MISMATCH", "请先切换该成员的版本")
                found = True
                desired_bind = bind
            else:
                desired_bind = bool((entry.get("axes") or {}).get("bind"))
            members.append(
                {
                    "ref": {**asdict(current), "member": entry["member"]},
                    "visible": bool((entry.get("axes") or {}).get("visible", True)),
                    "bind": desired_bind,
                }
            )
        if not found:
            if not bind:
                return _outcome({"allowed": False, "changed": False})
            public_ref = {
                **asdict(requested),
                "member": qualified_member(requested.package, requested.member),
            }
            members.append({"ref": public_ref, "visible": True, "bind": True})
        return self.update_members(agent_id=agent_id, members=members)
