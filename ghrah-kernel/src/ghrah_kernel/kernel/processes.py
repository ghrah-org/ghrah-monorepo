# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""Kernel 唯一持有子进程创建、信号与等待。"""

import asyncio
import os
import secrets
from collections import Counter
from contextlib import ExitStack, suppress
from multiprocessing import Pipe
from multiprocessing.connection import Connection
from typing import TYPE_CHECKING

from ..endpoint import Endpoint
from ..launch import LaunchRecord
from ..process_reconciliation import EXIT_ACK
from ..wire import MessageConnection, MessageWire
from .peer import ProviderPeer
from .tables import Domain, ExitedDomain, KernelFault, Session

if TYPE_CHECKING:
    from ..windows_process import WindowsProcess


class Processes:
    def __init__(self, kernel):
        self.kernel = kernel
        self.domains: dict[str, Domain] = {}
        self.spawn_keys: dict[tuple[str, str], str] = {}
        self.history: dict[str, ExitedDomain] = {}
        self.retiring: set[str] = set()
        self._retired_schemes: set[str] = set()
        self._collection_scheduled = False
        self._spawn_lock = asyncio.Lock()

    async def spawn(
        self,
        service_key: str,
        kind: str,
        spawn_key: str,
        fixture: str = "normal",
        entry_key: str | None = None,
    ) -> dict:
        async with self._spawn_lock:
            if self.kernel._closing or self.kernel.shutdown.active:
                raise KernelFault("PROVIDER_UNAVAILABLE", "内核正在结束")
            return await self._spawn(service_key, kind, spawn_key, fixture, entry_key)

    async def _spawn(
        self, service_key: str, kind: str, spawn_key: str, fixture: str, entry_key: str | None
    ) -> dict:
        if not all(
            isinstance(value, str) and value for value in (service_key, kind, spawn_key, fixture)
        ) or (entry_key is not None and (not isinstance(entry_key, str) or not entry_key)):
            raise KernelFault("INVALID_ARGUMENT", "服务身份、种类与启动键必须非空")
        selected = entry_key if entry_key is not None else kind
        reference = self.spawn_keys.get((service_key, spawn_key))
        if reference is not None:
            old = self.get(reference)
            if old.kind != kind or old.fixture != fixture or old.entry_key != selected:
                raise KernelFault("REGISTRATION_CONFLICT", "同启动键的内容不同")
            if old.reaped:
                raise KernelFault("DOMAIN_RETIRED", "旧启动键不能复活实例")
            return old.snapshot()
        try:
            record = self.kernel.launch_catalog.select(selected, kind, fixture)
        except ValueError as exc:
            raise KernelFault("ACCESS_DENIED", str(exc)) from exc
        credential, enrollment = secrets.token_hex(16), secrets.token_hex(16)
        process, endpoint, caller = await self._launch(record, credential, enrollment)
        domain = Domain(
            self.kernel.new_id("domain"),
            service_key,
            kind,
            process,
            ProviderPeer(endpoint, self.kernel.rpc_control),
            fixture=fixture,
            spawn_key=spawn_key,
            entry_key=selected,
        )
        try:
            self.kernel.attach_caller(
                caller,
                credential,
                "service",
                domain.domain_id,
                principal=record.binding.principal,
                resolution_scope=record.binding.resolution_scope,
                diagnostics=record.binding.diagnostics,
            )
        except BaseException:
            caller.close()
            with suppress(ProcessLookupError):
                process.kill()
            try:
                await process.wait()
            finally:
                await endpoint.aclose()
                if os.name == "nt":
                    await asyncio.to_thread(process.close)
            raise
        self.domains[domain.domain_id] = domain
        domain.peer.event_handler = lambda message: self.kernel.events.receive(
            domain.domain_id, message
        )

        def disconnected():
            if not domain.expected_stop and domain.state not in ("stopped", "failed"):
                domain.state = "failed"
                self.kernel.notify_supervision(
                    {"type": "endpoint_failed", "domain_id": domain.domain_id}
                )
            self.kernel.events.domain_closed(domain.domain_id)
            self.kernel.streams.domain_closed(domain.domain_id)
            self.kernel.mappings.invalidate()

        domain.peer.failure_handler = disconnected
        self.spawn_keys[(service_key, spawn_key)] = domain.domain_id
        self.kernel.enrollments[domain.domain_id] = enrollment
        domain.monitor = asyncio.create_task(self._monitor(domain))
        domain.monitor.add_done_callback(lambda _: self.schedule_collection())
        return self.status(domain.domain_id)

    async def _launch(
        self, record: LaunchRecord, credential: str, enrollment: str
    ) -> tuple[asyncio.subprocess.Process | WindowsProcess, Endpoint, Connection | MessageWire]:
        if os.name == "nt":
            from ..windows_worker import launch_worker

            try:
                return await launch_worker(record, credential, enrollment)
            except (OSError, ValueError, ExceptionGroup) as exc:
                raise KernelFault(
                    "PROVIDER_UNAVAILABLE", f"Windows 受管连接启动失败：{exc}"
                ) from exc
        with ExitStack() as parents, ExitStack() as children:
            provider_parent, provider_child = Pipe(duplex=True)
            parents.enter_context(provider_parent)
            children.enter_context(provider_child)
            caller_parent, caller_child = Pipe(duplex=True)
            parents.enter_context(caller_parent)
            children.enter_context(caller_child)
            endpoint = self.kernel.endpoint_factory(MessageConnection(provider_parent))
            try:
                process = await asyncio.create_subprocess_exec(
                    *record.command,
                    "--provider-fd",
                    str(provider_child.fileno()),
                    "--caller-fd",
                    str(caller_child.fileno()),
                    "--credential",
                    credential,
                    "--enrollment",
                    enrollment,
                    "--config-json",
                    record.configuration,
                    env={**os.environ, **dict(record.environment)},
                    pass_fds=(provider_child.fileno(), caller_child.fileno()),
                    start_new_session=True,
                )
            except BaseException:
                await endpoint.aclose()
                raise
            parents.pop_all()
        return process, endpoint, caller_parent

    async def _monitor(self, domain: Domain) -> None:
        domain.exit_code = await domain.process.wait()
        if os.name == "nt":
            # Job 回收会同步等待进程句柄，放到线程里避免阻塞内核事件循环。
            await asyncio.to_thread(domain.process.close)
        domain.reaped = True
        self.kernel.events.domain_closed(domain.domain_id)
        self.kernel.streams.domain_closed(domain.domain_id)
        if domain.state not in ("stopped", "failed"):
            domain.state = "stopped" if domain.expected_stop else "failed"
        self.kernel.mappings.invalidate()
        self.kernel.notify_supervision(
            {"type": "process_exited", "domain": self.status(domain.domain_id)}
        )
        await domain.peer.aclose()

    def acknowledge_exit(self, session: Session, arguments: dict) -> dict:
        """只允许已协商的管理会话，按完整启动身份确认已回收的域。"""
        if (
            session.role != "bootstrap"
            or not session.active
            or session.hello.get(EXIT_ACK) is not True
        ):
            raise KernelFault("ACCESS_DENIED", "未协商退出确认")
        if (
            not isinstance(arguments, dict)
            or arguments.keys() != {"service_key", "spawn_key", "domain_id"}
            or not all(isinstance(value, str) and value for value in arguments.values())
        ):
            raise KernelFault("INVALID_ARGUMENT", "退出确认须提供精确域、服务和启动键")
        reference = arguments["domain_id"]
        domain = self.get(reference)
        if self.spawn_keys.get((arguments["service_key"], arguments["spawn_key"])) != reference:
            raise KernelFault("STALE_REFERENCE", "退出确认的启动身份不匹配")
        if reference not in self.history and reference not in self.retiring:
            if not domain.reaped or type(domain.exit_code) is not int:
                raise KernelFault("EXIT_BUSY", "进程尚未回收")
            if any(item["domain_id"] == reference for item in self.kernel.policy_requests.values()):
                raise KernelFault("EXIT_BUSY", "该域仍有未结算的超时裁定")
            self.retiring.add(reference)
            self.kernel.enrollments.pop(reference, None)
            if self.kernel.root_ns in domain.schemes.values():
                self.kernel.root_ns = None
            self.kernel.fact_revision += 1
            self.kernel.changed.set()
        self.collect()
        return {**arguments, "confirmed": True}

    def schedule_collection(self) -> None:
        """在占用者退出后合并一轮回收，不依赖管理器继续查询状态。"""
        if not self._collection_scheduled and (self.retiring or self._retired_schemes):
            self._collection_scheduled = True
            asyncio.get_running_loop().call_soon(self._collect_scheduled)

    def _collect_scheduled(self) -> None:
        self._collection_scheduled = False
        self.collect()

    def collect(self) -> None:
        """确认后按实际使用者释放进程和方案。日常清理不遍历去重历史。"""
        if not self.retiring and not self._retired_schemes:
            return
        kernel = self.kernel
        if self.retiring:
            pinned = set(self._inflight_domains())
            pinned.update(session.domain_id for session in kernel.sessions.values())
            for lease in kernel.mappings.budget.reservations.values():
                pinned.update((lease.producer, lease.domain))
            for reference in self.retiring - pinned:
                domain = self.domains[reference]
                if domain.monitor is not None and not domain.monitor.done():
                    continue
                self.history[reference] = ExitedDomain.from_domain(domain)
                self._retired_schemes.update(domain.schemes.values())
                del self.domains[reference]
                self.retiring.remove(reference)
        kernel.references.prune()
        # 原调用结果、在途 open 和仍可关闭的旧句柄都可能依赖方案身份。
        retained = {node.basis[0] for node in kernel.references.nodes.values() if node.basis}
        retained.update(obj.scheme_id for obj in kernel.objects.values())
        for scheme_id in self._retired_schemes - retained:
            kernel.schemes.pop(scheme_id, None)
            self._retired_schemes.remove(scheme_id)

    def _inflight_domains(self):
        kernel = self.kernel
        return (
            kernel.schemes[kernel.references.nodes[item.source].basis[0]].domain_id
            for item in kernel.invocations.values()
            if not item.task.done()
        )

    def statuses(self, *, include_confirmed: bool = True) -> list[dict]:
        """按域汇总一次在途调用，整张服务图共用同一时点的计数。"""
        inflight = Counter(self._inflight_domains())
        records = [
            {**domain.snapshot(), "inflight": inflight[domain.domain_id]}
            for domain in self.domains.values()
            if include_confirmed or domain.domain_id not in self.retiring
        ]
        if include_confirmed:
            records.extend({**item.snapshot(), "inflight": 0} for item in self.history.values())
        return records

    def status(self, reference):
        domain = self.get(reference)
        inflight = sum(target == domain.domain_id for target in self._inflight_domains())
        return {**domain.snapshot(), "inflight": inflight}

    async def wait(self, reference: str, timeout_ms: int = 200) -> dict:
        """在已校验的预算内等待回收，返回当前状态。"""
        domain = self.get(reference)
        if not domain.reaped and timeout_ms:
            try:
                await asyncio.wait_for(asyncio.shield(domain.monitor), timeout_ms / 1000)
            except TimeoutError:
                pass
        return self.status(reference)

    async def drain(self, reference: str, timeout_ms: int = 50) -> dict:
        """停止接纳新工作，按已校验的预算等待已派发工作。"""
        domain = self.get(reference)
        if domain.state == "ready":
            domain.state = "draining"
        deadline = asyncio.get_running_loop().time() + timeout_ms / 1000
        while self.status(reference)["inflight"]:
            self.kernel.changed.clear()
            if deadline <= asyncio.get_running_loop().time():
                break
            try:
                await asyncio.wait_for(
                    self.kernel.changed.wait(), deadline - asyncio.get_running_loop().time()
                )
            except TimeoutError:
                break
        result = self.status(reference)
        return {**result, "drained": result["inflight"] == 0}

    def retire(self, reference: str) -> dict:
        """停止接收新工作并关闭域资源，保留进程回收事实。"""
        domain = self.get(reference)
        if not domain.reaped:
            domain.state = "stopped"
        self.kernel.events.domain_closed(domain.domain_id)
        self.kernel.streams.domain_closed(domain.domain_id)
        self.kernel.mappings.invalidate()
        return domain.snapshot()

    def get(self, reference: str) -> Domain | ExitedDomain:
        try:
            return self.domains.get(reference) or self.history[reference]
        except KeyError, TypeError:
            raise KernelFault("NOT_FOUND", "不存在该域实例") from None

    async def kill(self, reference: str, *, force=False) -> dict:
        domain = self.get(reference)
        if not domain.reaped:
            domain.expected_stop = True
            if domain.state not in ("stopped", "failed"):
                domain.state = "stopping"
            # 先终结本域流，再发终止信号：进程一退出管道就 EOF，若 terminal 还没落，
            # 在途 read 会偶发返回 eof=True，与 monitor 里的 domain_closed 抢跑。
            # stop() 幂等，monitor 之后重复调用无副作用。
            self.kernel.streams.domain_closed(domain.domain_id)
            self.kernel.mappings.invalidate()
            try:
                if force:
                    domain.forced = True
                    domain.process.kill()
                elif os.name == "nt":
                    # 组件从 Provider 连接的 EOF 开始有序收尾。
                    await domain.peer.aclose()
                else:
                    domain.process.terminate()
            except ProcessLookupError:
                pass
            try:
                await asyncio.wait_for(asyncio.shield(domain.monitor), timeout=0.2)
            except TimeoutError:
                if domain.process.returncode is None:
                    domain.forced = True
                    domain.process.kill()
                await domain.monitor
        return self.status(reference)

    async def aclose(self) -> None:
        async with self._spawn_lock:
            for domain in list(self.domains.values()):
                await self.kill(domain.domain_id)
