# SPDX-License-Identifier: Apache-2.0
"""同一次登记修订的只读目录。这里不持有活动句柄或桌面状态。"""

from dataclasses import dataclass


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

    def directory(self, *, desktop: bool = False) -> dict[str, object]:
        """原目录只保留固定挂载字段，桌面协议另带精确发布和组件名。"""
        return {"schema": 1, "nodes": self._nodes(published=desktop)}

    def page(self, epoch: str) -> dict[str, object]:
        """普通页的完整发布快照，修订只在同一登记进程中可比较。"""
        return {
            "schema": 2,
            "epoch": epoch,
            "revision": self.revision,
            "nodes": self._nodes(published=True),
        }

    def _nodes(self, *, published: bool) -> list[dict[str, object]]:
        result = []
        for item in self.nodes:
            node: dict[str, object] = {
                "id": item.id,
                "owner": item.owner,
                "slot": item.slot,
                "module": item.module,
            }
            if item.parent:
                node["parent"] = {"id": item.parent.id, "owner": item.parent.owner}
            if published:
                node.update(publication=item.publication, component=item.component)
            result.append(node)
        return result
