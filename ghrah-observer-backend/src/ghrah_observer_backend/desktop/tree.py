# SPDX-License-Identifier: Apache-2.0
"""从一份槽序列构造只读父子索引。根以外的节点允许暂时脱离。"""

from collections import defaultdict
from collections.abc import Mapping
from dataclasses import dataclass, field
from types import MappingProxyType


@dataclass(frozen=True, slots=True)
class Location:
    """一个父节点的局部插槽。"""

    parent: str
    slot: str


type Slots = Mapping[Location, tuple[str, ...]]


def _check_cycles(nodes: tuple[str, ...], parents: Mapping[str, Location]) -> None:
    # 从所有分支出发，已经走完的路径可以复用。深层装配无需递归。
    checked: set[str] = set()
    for node in nodes:
        path: set[str] = set()
        while node in parents and node not in checked:
            if node in path:
                raise ValueError("节点的父链成环")
            path.add(node)
            node = parents[node].parent
        checked.update(path)


@dataclass(frozen=True, slots=True)
class NodeTree:
    """根和其余节点共同限定引用范围。槽内顺序由该种关系解释。"""

    root: str
    nodes: tuple[str, ...]
    slots: Slots
    _parents: Mapping[str, Location] = field(init=False, repr=False, compare=False)
    _children: Mapping[str, tuple[str, ...]] = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "nodes", tuple(self.nodes))
        valid = set(self.nodes)
        if not self.root or "" in valid or self.root in valid or len(valid) != len(self.nodes):
            raise ValueError("节点引用为空或重复")
        parents: dict[str, Location] = {}
        children: dict[str, list[str]] = defaultdict(list)
        slots = {location: tuple(items) for location, items in self.slots.items()}
        for location, items in slots.items():
            if not location.slot or (location.parent != self.root and location.parent not in valid):
                raise ValueError("槽名为空或父节点不存在")
            for child in items:
                if child not in valid or child in parents:
                    raise ValueError("子节点不存在、指向根或重复挂载")
                parents[child] = location
            children[location.parent].extend(items)
        _check_cycles(self.nodes, parents)
        groups = {parent: tuple(items) for parent, items in children.items()}
        object.__setattr__(self, "slots", MappingProxyType(slots))
        object.__setattr__(self, "_parents", MappingProxyType(parents))
        object.__setattr__(self, "_children", MappingProxyType(groups))

    @property
    def unmounted(self) -> tuple[str, ...]:
        """只列出脱离的分支根，不向桌面添加虚构的父边。"""
        return tuple(node for node in self.nodes if node not in self._parents)

    def parent_of(self, child: str) -> Location | None:
        """返回实际父位置。根和未挂载项没有父位置。"""
        return self._parents.get(child)

    def children_of(self, parent: str, slot: str) -> tuple[str, ...]:
        """按槽内顺序读取直接子节点。"""
        return self.slots.get(Location(parent, slot), ())

    def path_to_root(self, node: str) -> tuple[str, ...] | None:
        """从自身到根，脱离分支内的任一节点均无完整路径。"""
        path = [node]
        while node != self.root:
            if (location := self.parent_of(node)) is None:
                return None
            node = location.parent
            path.append(node)
        return tuple(path)

    def descendants_of(self, node: str) -> tuple[str, ...]:
        """按层返回这棵树中的全部后代，不包含自身。"""
        result = list(self._children.get(node, ()))
        for child in result:
            result.extend(self._children.get(child, ()))
        return tuple(result)
