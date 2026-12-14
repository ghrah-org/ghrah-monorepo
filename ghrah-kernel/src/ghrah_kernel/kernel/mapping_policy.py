# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""安装代的映射接纳、限时排空与代次隔离。"""

import asyncio
import os
from dataclasses import dataclass, field
from uuid import uuid4

from .tables import KernelFault

MAX_DRAIN_MS = 5_000


@dataclass(slots=True)
class Admission:
    identifier: str = field(default_factory=lambda: uuid4().hex)
    deadline: float | None = None
    expired: bool = False


class MappingPolicy:
    def __init__(self, mappings, available: bool):
        self.mappings = mappings
        initial = os.getenv("GHRAH_MAPPING_ADMISSION", "enabled")
        if initial not in ("enabled", "disabled"):
            raise ValueError("GHRAH_MAPPING_ADMISSION 必须为 enabled 或 disabled")
        self.drain_ms = int(os.getenv("GHRAH_MAPPING_DRAIN_MS", "1000"))
        if not 0 <= self.drain_ms <= MAX_DRAIN_MS:
            raise ValueError("GHRAH_MAPPING_DRAIN_MS 必须在 0..5000 范围内")
        self.available = available
        self.state = initial if available else "disabled"
        self.admission = Admission() if self.state == "enabled" else None
        self.timer: asyncio.TimerHandle | None = None
        self.timed_out = False
        self.revoked_establishments = 0

    def start(self) -> Admission:
        """为新传输取得接纳代。"""
        self.refresh()
        if self.state != "enabled":
            raise KernelFault("MAPPING_ADMISSION_CLOSED", "安装代已关闭新映射接纳")
        assert self.admission is not None
        return self.admission

    def check(self, admission: Admission) -> None:
        """已接纳请求只可在所属代的排空期限内建立或交接。"""
        if admission.expired or (
            admission.deadline is not None
            and asyncio.get_running_loop().time() >= admission.deadline
        ):
            raise KernelFault("MAPPING_DRAIN_TIMED_OUT", "本接纳代的映射排空期限已到")
        if admission is not self.admission or self.state == "disabled":
            raise KernelFault("STALE_REFERENCE", "映射接纳代已退役")

    def authorize(self, session, capability) -> None:
        """管理操作要求引导会话的当前进程管理能力。"""
        kernel = self.mappings.kernel
        if session.role != "bootstrap" or capability != session.hello.get("proc_handle"):
            raise KernelFault("ACCESS_DENIED", "映射策略需要引导会话的管理能力")
        handle, _, scheme = kernel._target(session, capability)
        if scheme.scheme_id != kernel.proc_id or "kill" not in handle.actions:
            raise KernelFault("ACCESS_DENIED", "进程管理能力已失效")

    def configure(self, mode, budget) -> dict:
        """应用安装代的停用或重新启用请求。"""
        kernel = self.mappings.kernel
        if kernel._closing or kernel.shutdown.active:
            raise KernelFault("SHUTTING_DOWN", "内核正在停机")
        if mode == "disable":
            if budget is None:
                budget = self.drain_ms
            if type(budget) is not int or not 0 <= budget <= MAX_DRAIN_MS:
                raise KernelFault("INVALID_ARGUMENT", "映射排空预算必须在 0..5000 ms")
            self.disable(budget)
        elif mode == "enable" and budget is None:
            self.refresh()
            if not self.available:
                raise KernelFault("NOT_SUPPORTED", "安装代未配置可启用的映射后端")
            if self.state == "draining":
                raise KernelFault("MAPPING_POLICY_CONFLICT", "本接纳代仍在排空")
            if self.state == "disabled":
                self.state = "enabled"
                self.admission = Admission()
                self.timed_out = False
                self.revoked_establishments = 0
        else:
            raise KernelFault("INVALID_ARGUMENT", "映射策略要求 enable 或 disable")
        return self.status()

    def disable(self, budget: int) -> None:
        """关闭新接纳。重复停用只可缩短已有排空期限。"""
        if self.state == "disabled":
            return
        loop = asyncio.get_running_loop()
        deadline = loop.time() + min(budget, self.drain_ms) / 1000
        assert self.admission is not None
        if self.admission.deadline is not None:
            deadline = min(deadline, self.admission.deadline)
        self.state = "draining"
        self.admission.deadline = deadline
        if self.timer is not None:
            self.timer.cancel()
        self.timer = loop.call_at(deadline, self.deadline_reached)
        self.refresh()

    def deadline_reached(self):
        self.timer = None
        self.refresh()

    def refresh(self) -> None:
        """在排空完成或到期时关闭本代。"""
        if self.state != "draining":
            return
        mappings = self.mappings
        assert self.admission is not None and self.admission.deadline is not None
        generation = self.admission.identifier
        mappings.protocol.prune()
        grants = [
            key for key, grant in mappings.pending.items() if grant.admission is self.admission
        ]
        pending = sum(not mappings.pending[key].delivered for key in grants) + sum(
            epoch == generation for _, epoch in mappings.budget.waiting.values()
        )
        reserved = any(
            record.generation == generation for record in mappings.budget.reservations.values()
        )
        live = bool(pending or mappings.protocol.transfers or reserved)
        loop = asyncio.get_running_loop()
        if live and loop.time() < self.admission.deadline:
            if self.timer is None:
                self.timer = loop.call_at(self.admission.deadline, self.deadline_reached)
            return
        self.state = "disabled"
        self.timed_out = live
        self.admission.expired = live
        self.revoked_establishments = pending
        if self.timer is not None:
            self.timer.cancel()
            self.timer = None
        mappings.protocol.transfers.clear()
        mappings.kernel.calls.results.prune()
        mappings.kernel.calls.requests.prune()
        fault = KernelFault("MAPPING_DRAIN_TIMED_OUT", "本接纳代的映射排空期限已到")
        for key in grants:
            # 宿主交付成功后由结算账本保留占用。
            mappings.close(key, fault)
        mappings.budget.wake()
        mappings.kernel.changed.set()

    def status(self) -> dict:
        """返回当前接纳状态、排空结果和保留的资源量。"""
        self.refresh()
        mappings = self.mappings
        return {
            "state": self.state,
            "admission_generation": self.admission.identifier if self.admission else None,
            "drain_deadline": self.admission.deadline if self.admission else None,
            "drain_limit_ms": self.drain_ms,
            "drain_timed_out": self.timed_out,
            "revoked_establishments": self.revoked_establishments,
            "pending_establishments": len(mappings.pending) + len(mappings.budget.waiting),
            "live_transfers": len(mappings.protocol.transfers),
            "reserved_bytes": sum(record.size for record in mappings.budget.reservations.values()),
        }
