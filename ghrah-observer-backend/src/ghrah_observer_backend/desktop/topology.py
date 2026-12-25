# SPDX-License-Identifier: Apache-2.0
"""同一组应用和图形实体的所有权与挂载关系。"""

from collections import defaultdict
from collections.abc import Mapping
from dataclasses import InitVar, dataclass, field
from enum import StrEnum
from types import MappingProxyType

from ..surface import Surface
from .tree import Location, NodeTree, Slots


@dataclass(frozen=True, slots=True)
class ApplicationInstance:
    """本桌面上一次应用运行的身份。关掉最后一扇窗仍可保留实例。"""

    id: str
    entry: str


class Role(StrEnum):
    """实体创建时确定的结构角色。原生顶层没有自有 Web 内容槽，仅可接纳借入项。"""

    WINDOW = "window/v1"
    SINGLE_WINDOW = "single-window/v1"
    NATIVE_WINDOW = "native-window/v1"
    CONTENT = "content/v1"


@dataclass(frozen=True, slots=True)
class DesktopSurface(Surface):
    """桌面为图形实体指定的角色与终身所有者。"""

    role: Role
    owner: str


def _ownership(
    root: str,
    instances: tuple[ApplicationInstance, ...],
    surfaces: tuple[DesktopSurface, ...],
) -> NodeTree:
    entries = {app.id: app.entry for app in instances}
    if len(set(entries.values())) != len(instances) or "" in entries.values():
        raise ValueError("实例或入口重复，或入口为空")
    owned: dict[str, list[str]] = defaultdict(list)
    native = {item.owner for item in surfaces if item.role is Role.NATIVE_WINDOW}
    for item in surfaces:
        if item.owner not in entries or item.publication != entries[item.owner]:
            raise ValueError("所有者不存在或实体来源与入口不符")
        if not isinstance(item.role, Role):
            raise ValueError("未知的桌面角色")
        if item.owner in native and item.role is not Role.NATIVE_WINDOW:
            raise ValueError("同一实例不能混合持有原生顶层和 Web 实体")
        owned[item.owner].append(item.id)
    slots = {Location(root, "instances"): tuple(entries)}
    for owner, items in owned.items():
        slots[Location(owner, "owned")] = tuple(items)
    return NodeTree(root, (*entries, *(item.id for item in surfaces)), slots)


@dataclass(frozen=True, slots=True)
class Loan:
    """一次接纳只对应一条外借边。原窗关闭后允许由所有者保管。"""

    binding: str
    surface: str
    destination: Location
    origin: Location | None


def _check_loans(
    tree: NodeTree, surfaces: Mapping[str, DesktopSurface], loans: tuple[Loan, ...]
) -> None:
    bindings = {tree.root, *surfaces, *(item.owner for item in surfaces.values())}
    guests: set[str] = set()
    for loan in loans:
        if not loan.binding or loan.binding in bindings or loan.surface in guests:
            raise ValueError("接纳标识或外借内容重复")
        bindings.add(loan.binding)
        guests.add(loan.surface)
        if loan.destination.slot != "guest" or tree.parent_of(loan.surface) != loan.destination:
            raise ValueError("接纳与挂载不一致")
        if loan.origin is not None:
            parent = surfaces.get(loan.origin.parent)
            if (
                loan.origin.slot != "tabs"
                or parent is None
                or parent.role is not Role.WINDOW
                or parent.owner != surfaces[loan.surface].owner
            ):
                raise ValueError("归还位置必须是所有者的普通窗口")
    for location, items in tree.slots.items():
        if location.slot != "guest":
            continue
        host = surfaces.get(location.parent)
        if host is None or host.role not in (Role.WINDOW, Role.NATIVE_WINDOW) or len(items) != 1:
            raise ValueError("仅普通窗口和原生窗口可以接纳单项外借内容")
        if items[0] not in guests or surfaces[items[0]].owner == host.owner:
            raise ValueError("跨实例挂载必须有唯一接纳")


def _check_attachment(tree: NodeTree, surfaces: Mapping[str, DesktopSurface]) -> None:
    main = Location(tree.root, "main")
    for location, items in tree.slots.items():
        if location == main or location.slot == "guest":
            continue
        parent = surfaces.get(location.parent)
        if parent is None or parent.role not in (Role.WINDOW, Role.SINGLE_WINDOW):
            raise ValueError("挂载目标必须是具有内容槽的窗口")
        expected = "content" if parent.role is Role.SINGLE_WINDOW else "tabs"
        if location.slot != expected:
            raise ValueError("目标窗口未声明该槽")
        if any(surfaces[key].owner != parent.owner for key in items):
            raise ValueError("未经接纳不能跨实例挂载")
    for item in surfaces.values():
        position = tree.parent_of(item.id)
        if (position == main) != (item.role is not Role.CONTENT):
            raise ValueError("所有窗口必须且只有窗口可以挂在桌面顶层")
        if item.role is Role.SINGLE_WINDOW and len(tree.children_of(item.id, "content")) != 1:
            raise ValueError("单项窗必须有且仅有一项内容")


@dataclass(frozen=True, slots=True)
class Topology:
    """从实例、实体和实际槽序列同时生成两棵树，只有整体合法才能发布。"""

    root: str
    instances: tuple[ApplicationInstance, ...]
    surfaces: tuple[DesktopSurface, ...]
    slots: InitVar[Slots]
    loans: tuple[Loan, ...] = ()
    ownership: NodeTree = field(init=False)
    attachment: NodeTree = field(init=False)
    by_id: Mapping[str, DesktopSurface] = field(init=False, repr=False, compare=False)

    def __post_init__(self, slots: Slots) -> None:
        object.__setattr__(self, "instances", tuple(self.instances))
        object.__setattr__(self, "surfaces", tuple(self.surfaces))
        ownership = _ownership(self.root, self.instances, self.surfaces)
        index = {item.id: item for item in self.surfaces}
        attachment = NodeTree(self.root, tuple(index), slots)
        _check_attachment(attachment, index)
        object.__setattr__(self, "loans", tuple(self.loans))
        _check_loans(attachment, index, self.loans)
        object.__setattr__(self, "by_id", MappingProxyType(index))
        object.__setattr__(self, "ownership", ownership)
        object.__setattr__(self, "attachment", attachment)

    def owned_by(self, instance: str, role: Role) -> tuple[str, ...]:
        """按所有权查询指定角色，包含暂未挂载的实体。"""
        items = self.ownership.children_of(instance, "owned")
        return tuple(key for key in items if self.by_id[key].role is role)

    def windows_of(self, instance: str) -> tuple[str, ...]:
        """从自有实体派生窗口集合，不代表前后台顺序。"""
        items = self.ownership.children_of(instance, "owned")
        return tuple(key for key in items if self.by_id[key].role is not Role.CONTENT)
