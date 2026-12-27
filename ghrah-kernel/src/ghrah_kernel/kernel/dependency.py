# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""只按内核对象身份、已派发的占用者和受管会话声明的同步依赖判断。"""

from collections import Counter

from ..client import PROVIDER_SLOTS
from ..dependency import DEPENDENCY
from .tables import Invocation, KernelFault, Session


def _live(call):
    return call is not None and not call.stop_reason and not call.terminal.is_set()


class Dependencies:
    """每个处理器一次声明一个必需结果。记录只留在相应的调用上。"""

    def __init__(self, kernel):
        self.kernel = kernel
        self.rejected = self.withdrawn = self.inflight_cycles = 0

    def _edges(self):
        calls = self.kernel.invocations
        edges = {}
        for parent in calls.values():
            if parent.waiting_for and _live(parent):
                child = calls.get(parent.waiting_for[0])
                if _live(child) and child.observed and child.owner.active:
                    edges[parent.invocation_id] = child
        return edges

    def _domain(self, call):
        return self.kernel.schemes[self.kernel.objects[call.object_id].scheme_id].domain_id

    def stats(self) -> dict:
        """汇总等待原因，不向诊断会话泄露其他会话的句柄与调用号。"""
        edges = self._edges()
        holders = [c for c in self.kernel.invocations.values() if _live(c) and c.dispatched]
        objects = {c.object_id for c in holders}
        slots = Counter(self._domain(c) for c in holders)
        waiting = [c for c in edges.values() if not c.dispatched]
        return {
            "active": len(edges),
            "object": sum(c.object_id in objects for c in waiting),
            "capacity": sum(
                c.object_id not in objects and slots[self._domain(c)] == PROVIDER_SLOTS
                for c in waiting
                if self._domain(c) is not None
            ),
            "rejected": self.rejected,
            "withdrawn": self.withdrawn,
            "inflight_cycles": self.inflight_cycles,
        }

    def check(self, session: Session, meta: dict, child: Invocation, *, admitted=False):
        """同步执行到登记或拒绝，中间不得让出事件循环。"""
        if "sync_parent" not in meta:
            return None
        key = meta["sync_parent"]
        if not isinstance(key, str) or not key:
            raise KernelFault("INVALID_ARGUMENT", "同步来源必须是调用编号")
        if not session.domain_id or session.hello.get(DEPENDENCY) is not True:
            raise KernelFault("ACCESS_DENIED", "只有协商过的受管实例可声明依赖")
        calls = self.kernel.invocations
        parent = calls.get(key)
        if not _live(parent) or not parent.dispatched or self._domain(parent) != session.domain_id:
            raise KernelFault("INVALID_DEPENDENCY", "当前实例没有对应的活动处理器")
        if not _live(child):
            return None
        edges = self._edges()
        if key in edges and (edges[key] is not child or parent.waiting_for[1]):
            raise KernelFault("DEPENDENCY_BUSY", "同一处理器已有同步等待")
        edges[key] = child
        # 从所有声明等待的占用者开始，逐轮移除有任一进展路径的占用者。
        # 满载只有在全部名额都被剩余集合占有时才能构成阻塞。
        while key in edges:
            objects = {calls[k].object_id for k in edges}
            slots = Counter(self._domain(calls[k]) for k in edges)
            stuck = {}
            for k, target in edges.items():
                if target.dispatched:
                    blocked = target.invocation_id in edges
                else:
                    blocked = (
                        target.object_id in objects or slots[self._domain(target)] == PROVIDER_SLOTS
                    )
                if blocked:
                    stuck[k] = target
            if len(stuck) == len(edges):
                if not admitted:
                    self.rejected += 1
                    raise KernelFault("WAIT_CYCLE", "同步调用将形成等待环，未受理")
                # 受理后才声明等待。只撤销已证实阻塞的未派发末端，保留真实结算。
                leaf = child
                seen = set()
                while leaf.dispatched:
                    if leaf.invocation_id in seen:
                        self.inflight_cycles += 1
                        raise KernelFault("WAIT_CYCLE_ACTIVE", "仅拒绝等待，原调用已派发")
                    seen.add(leaf.invocation_id)
                    leaf = edges[leaf.invocation_id]
                self.kernel.calls.interrupt(leaf, "CANCELLED")
                leaf.cycle = True
                self.withdrawn += 1
                return parent if leaf is not child else None
            edges = stuck
        return parent
