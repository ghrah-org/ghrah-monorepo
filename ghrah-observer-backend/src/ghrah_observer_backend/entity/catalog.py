# SPDX-License-Identifier: Apache-2.0
"""同一次登记修订的只读目录。这里不持有活动句柄或桌面状态。"""

from dataclasses import dataclass, replace


@dataclass(frozen=True, slots=True)
class Parent:
    """挂载目标必须是当前的精确父实例。"""

    id: str
    owner: str


@dataclass(frozen=True, slots=True)
class Node:
    """展示入口与发布身份，组件名称独立于下载地址。"""

    id: str
    owner: str
    component: str
    publication: str
    module: str
    slot: str
    parent: Parent | None


@dataclass(frozen=True, slots=True)
class Program:
    """选装程序仅在桌面出现，不需要 Web 构件下载地址。"""

    publication: str
    title: str


@dataclass(frozen=True, slots=True)
class Catalog:
    """一次读取绑定目录修订与全部可见节点。"""

    revision: int
    nodes: tuple[Node, ...]
    programs: tuple[Program, ...] = ()

    @property
    def roots(self) -> set[str]:
        """返回当前允许启动的根发布。"""
        return {n.publication for n in self.nodes if n.parent is None} | {
            p.publication for p in self.programs
        }

    def excluding(self, components: frozenset[str]) -> Catalog:
        """排除指定入口及其完整子树，不把失去父节点的子构件提升为入口。"""
        if not components:
            return self
        hidden = {Parent(n.id, n.owner) for n in self.nodes if n.component in components}
        while True:
            children = {Parent(n.id, n.owner) for n in self.nodes if n.parent in hidden}
            if children <= hidden:
                break
            hidden.update(children)
        return replace(
            self, nodes=tuple(n for n in self.nodes if Parent(n.id, n.owner) not in hidden)
        )

    def desktop_directory(self) -> dict[str, object]:
        """桌面快照已在外层提供桌面身份和目录修订。"""
        return {"schema": 1, "nodes": self._nodes()}

    def page(self, epoch: str) -> dict[str, object]:
        """普通页的完整发布快照，修订只在同一登记进程中可比较。"""
        return {"schema": 1, "epoch": epoch, "revision": self.revision, "nodes": self._nodes()}

    def _nodes(self) -> list[dict[str, object]]:
        result = []
        for item in self.nodes:
            node: dict[str, object] = {
                "id": item.id,
                "owner": item.owner,
                "component": item.component,
                "publication": item.publication,
                "slot": item.slot,
                "module": item.module,
            }
            if item.parent:
                node["parent"] = {"id": item.parent.id, "owner": item.parent.owner}
            result.append(node)
        return result
