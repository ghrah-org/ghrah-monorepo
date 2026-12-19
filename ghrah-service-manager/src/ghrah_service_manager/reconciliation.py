# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""跟踪没有收到确定回执的启动，只有原请求仍有效时才允许接续。"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import TYPE_CHECKING

from ghrah_kernel.client import RemoteError
from ghrah_kernel.process_reconciliation import (
    ExitConfirmations,
    Launch,
    not_created,
    supervision_snapshot,
    transient_snapshot,
)

from .recovery import StartIntent
from .timeout_policy import acknowledge_timeouts

if TYPE_CHECKING:
    from .services import ServiceManager


@dataclass(slots=True)
class PendingLaunch:
    """未进入接纳流程的启动，身份与后续的人工启动相互独立。"""

    launch: Launch
    intent: StartIntent
    generation: int
    request: asyncio.Task[dict]
    domain_id: str | None = None
    observation: str = "请求仍在途"

    def observe(self, snapshot: dict) -> dict | None:
        """迟到的原始回执也可证明创建，退出事实以同域的最新快照为准。"""
        found = self.launch.find(snapshot, self.domain_id)
        if (
            self.request.done()
            and not self.request.cancelled()
            and self.request.exception() is None
        ):
            receipt = self.launch.check(self.request.result(), self.domain_id)
            found = self.launch.check(found, receipt["domain_id"]) if found else receipt
        if found:
            self.domain_id = found["domain_id"]
            self.observation = (
                f"域 {self.domain_id} 已退出" if found["reaped"] else f"域 {self.domain_id} 待回收"
            )
        elif self.request.done():
            self.observation = "快照未找到匹配域，创建结果未知"
        return found

    def diagnostic(self) -> str:
        """保留可在 Kernel 进程记录中检索的身份。"""
        return (
            f"无法确认启动操作：{self.launch.service}/{self.launch.key}"
            f"（代次 {self.generation}），{self.observation}"
        )


class Reconciliation:
    """在服务图锁内提交对账结果。已对外报告失败的启动只能回收。"""

    def __init__(self, manager: ServiceManager) -> None:
        self.manager = manager
        self.pending: dict[str, PendingLaunch] = {}
        self.waiters: dict[str, asyncio.Future] = {}
        self.exits = ExitConfirmations(manager.client)

    def interrupt(self, key: str) -> None:
        """停止只打断本地等待。原请求仍由对账记录持有。"""
        if waiter := self.waiters.get(key):
            waiter.cancel()

    async def spawn(self, launch: Launch, generation: int, intent: StartIntent | None) -> dict:
        """登记请求后等待原始回执，等待丢失时尝试在原期限内接续。"""
        manager = self.manager
        key = launch.service
        service = manager.services[key]
        request = asyncio.create_task(
            manager.client.spawn(
                key, service.launch.kind, spawn_key=launch.key, entry_key=service.launch.key
            )
        )
        request.add_done_callback(lambda task: None if task.cancelled() else task.exception())
        pending = PendingLaunch(
            launch, intent if intent is not None else StartIntent(), generation, request
        )
        self.waiters[key] = asyncio.shield(request)
        try:
            domain = launch.check(await self.waiters[key])
        except asyncio.CancelledError:
            self.pending[key] = pending
            raise
        except (RuntimeError, ValueError, OSError) as exc:
            if not_created(exc):
                raise
            self.pending[key] = pending
            pending.observation = str(exc) or type(exc).__name__
            if isinstance(exc, ConnectionError):
                raise
            snapshot = await supervision_snapshot(manager.client)
            domain = pending.observe(snapshot)
            if not domain or domain["reaped"] or domain["state"] not in ("starting", "ready"):
                raise
            manager._check_start_intent(key)
            if intent is not None:
                pending.intent.check(manager, key)
            by_id = {item["domain_id"]: item for item in snapshot["domains"]}
            for dependency in service.dependencies:
                instance = manager._running[dependency]
                actual = by_id.get(instance.domain_id)
                if (
                    not actual
                    or actual["state"] != "ready"
                    or actual["reaped"]
                    or not instance.matches(actual)
                ):
                    raise RuntimeError(f"启动对账时依赖已失效：{dependency}") from exc
        finally:
            self.waiters.pop(key, None)
        self.pending.pop(key, None)
        return domain

    async def reconcile(self, snapshot: dict) -> None:
        """只清理已失去接续资格的旧启动，不向新实例写入任何记录。"""
        for key, pending in tuple(self.pending.items()):
            domain = pending.observe(snapshot)
            task = pending.request
            if domain:
                if not domain["reaped"]:
                    domain = pending.launch.check(
                        await self.manager.client.kill(domain["domain_id"]), pending.domain_id
                    )
                if not domain["reaped"]:
                    self.manager.failed[key] = pending.diagnostic()
                    continue
                self.exits.cleaned(pending.launch, domain)
                if not task.done():
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
                reason = f"启动域 {domain['domain_id']} 已回收，退出码 {domain['exit_code']}"
            elif task.done() and not task.cancelled() and not_created(task.exception()):
                reason = "启动请求已明确拒绝，未创建进程域"
            else:
                self.manager.failed[key] = pending.diagnostic()
                continue
            del self.pending[key]
            if self.manager._desired.get(key) == "stopped":
                self.manager.failed.pop(key, None)
            else:
                self.manager.failed[key] = reason

    async def refresh(self) -> None:
        """主动核对一次。暂时无法读取时保留责任，由后续监督继续核对。"""
        if not self.pending:
            return
        try:
            async with asyncio.timeout(1):
                await self.reconcile(await supervision_snapshot(self.manager.client))
        except (RuntimeError, OSError) as exc:
            if not transient_snapshot(exc):
                raise
            for key, pending in self.pending.items():
                pending.observation = f"对账超时或视图已过期，{exc}"
                self.manager.failed[key] = pending.diagnostic()

    async def close_requests(self) -> None:
        """只结束本地等待，不以取消等待作为未创建的证据。"""
        tasks = [item.request for item in self.pending.values() if not item.request.done()]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    def _check_names_exit(self, domain: dict) -> None:
        manager = self.manager
        if manager._lost(domain):
            manager._closing = True
            raise RuntimeError(
                f"命名根意外退出：{manager._names}，域 {domain['domain_id']}，"
                f"退出码 {domain['exit_code']}"
            )

    async def watch(self) -> None:
        """从引导起监督命名根，就绪后归并普通服务退出。"""
        manager = self.manager
        failures = 0
        while not manager._closing:
            try:
                await manager.client.wait_supervision(timeout_ms=200)
            except RemoteError as exc:
                if exc.code != "WAIT_TIMEOUT":
                    raise
            if manager._closing:
                return
            try:
                snapshot = await supervision_snapshot(manager.client)
                failures = 0
            except (RemoteError, TimeoutError) as exc:
                failures += 1
                if not transient_snapshot(exc) or failures >= 3:
                    raise
                continue
            by_id = {domain["domain_id"]: domain for domain in snapshot["domains"]}
            # 就绪钩子可能占着锁，命名根退出须能打断正在执行的引导。
            root = manager._running.get(manager._names)
            if root is not None and root.domain_id in by_id:
                self._check_names_exit(root.launch.check(by_id[root.domain_id], root.domain_id))
            # 通知可能溢出。引导期间或最后一个服务退出后仍以快照核对待办。
            await acknowledge_timeouts(
                manager.client,
                snapshot["policy_requests"],
                by_id,
                manager._running,
                manager._desired,
            )
            if manager._booting and not self.pending:
                continue
            async with manager._lock:
                if manager._closing:
                    return
                await self.reconcile(snapshot)
                await self.exits.flush(snapshot)
                if manager._booting:
                    continue
                await self._retire_exits(by_id)

    async def _retire_exits(self, by_id: dict[str, dict]) -> None:
        manager = self.manager
        retired = set()
        recoverable = set()
        for key, instance in manager._running.items():
            domain = by_id.get(instance.domain_id)
            if domain is not None:
                instance.launch.check(domain, instance.domain_id)
            if domain is None or (
                not manager._lost(domain) and retired.isdisjoint(manager.services[key].dependencies)
            ):
                continue
            instance.status = domain
            if manager._lost(domain):
                code = domain["exit_code"]
                manager.failed[key] = (
                    f"服务意外退出，退出码 {code}" if domain["reaped"] else "服务端点断开"
                )
                if code != 0 and retired.isdisjoint(manager.services[key].dependencies):
                    recoverable.add(key)
            else:
                manager.failed[key] = "服务就绪依赖已退出"
            retired.add(key)
        for key in reversed(manager._running.copy()):
            if key not in retired:
                continue
            instance = manager._running[key]
            try:
                await manager._remove(key)
            except (RuntimeError, OSError) as exc:
                if key in manager._running:
                    raise
                manager.failed[key] += f"，撤回反馈：{exc}"
            if (
                not manager._closing
                and key in recoverable
                and instance.status["exit_code"] != 0
                and manager._desired.get(key) == "running"
            ):
                policy = manager.services[key].start_policy
                if policy.max_attempts:
                    recovery = manager._intents.setdefault(key, StartIntent()).recovery
                    recovery.mark_failure(policy, manager.failed[key])
                    if recovery.attempts < policy.max_attempts:
                        manager._job(key, recovering=True)
