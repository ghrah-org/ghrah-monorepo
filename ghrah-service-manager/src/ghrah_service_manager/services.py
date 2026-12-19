# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""服务期望状态、启动发布与退出收束。"""

import asyncio
from copy import deepcopy
from types import MappingProxyType

from ghrah_kernel.kernel_client import KernelClient
from ghrah_kernel.process_reconciliation import supervision_snapshot

from .activation import Instance, activate
from .agent_intents import AgentIntents
from .bindings import BindingPublisher
from .lifecycle import check_receipt
from .manifest import Service
from .observer_publication import ServicePublications
from .project_agent import agent_key
from .reconciliation import Reconciliation
from .recovery import StartIntent, start_job
from .retirement import remove, shutdown
from .service_graph import Reservation, ServiceGraph
from .service_policy import BootPolicy
from .service_status import ServiceSnapshot, ServiceStatus


class ServiceManager:
    """按服务串行执行远端操作，按精确启动身份提交服务图。"""

    def __init__(
        self,
        client: KernelClient,
        services: dict[str, Service],
        agent_template: str | None = None,
        agent_intents: AgentIntents | None = None,
        names: str | None = None,
        policy: BootPolicy | None = None,
    ) -> None:
        self.client = client
        self.services = services.copy()
        self.agent_template = agent_template
        self.agent_intents = agent_intents
        self._names = names
        self._policy = policy
        self.agent_recovery: dict[str, str] = {}
        self.agents: dict[str, dict] = {}
        self._graph = ServiceGraph(self.services, names)
        self._running = MappingProxyType(self._graph.running)
        self._intents = MappingProxyType(self._graph.intents)
        self.failed: dict[str, str] = {}
        self._lock = self._graph.lock
        self.namespace: str | None = None
        self._publisher = BindingPublisher(client)
        self._enabled: set[str] = set()
        self._desired: dict[str, str] = {}
        self._reconciliation = Reconciliation(self)
        self._view = ServiceStatus(self)
        self._publications = ServicePublications(services, self._hook)
        self._booting = True

    @property
    def _closing(self) -> bool:
        return self._graph.closing

    @_closing.setter
    def _closing(self, value: bool) -> None:
        self._graph.closing = value

    async def boot(self, initial: tuple[str, ...], *, agent_subject: str | None) -> None:
        """按装配顺序启动初始服务，然后恢复仍获准运行的 Project Agent。"""
        self._enabled = set(initial)
        self._desired.update(
            (key, "running" if key in self._enabled else "stopped")
            for key in self.services
            if key != self.agent_template
        )
        for key in initial:
            await self.start(key)
            if key == self._names:
                await self._reserve_paths()
        if agent_subject is not None:
            await self._restore_agents(agent_subject)
        await self._publications.initial()
        snapshot = await supervision_snapshot(self.client)
        await self._reconciliation.reconcile(snapshot)
        async with self._lock:
            by_id = {domain["domain_id"]: domain for domain in snapshot["domains"]}
            for key in initial:
                instance = self._running[key]
                domain = by_id.get(instance.domain_id)
                if domain is None or not instance.matches(domain) or self._lost(domain):
                    raise RuntimeError(f"引导服务在系统就绪前退出：{key}")
            self._booting = False

    async def snapshot(self) -> ServiceSnapshot:
        """在变更边界读取服务状态及实例数量。"""
        return await self._view.snapshot()

    async def _reserve_paths(self) -> None:
        for service in tuple(self.services.values()):
            paths = {
                item.path: None
                for item in service.bindings
                if item.path not in self._publisher.revisions
            }
            if paths:
                await self._publisher.commit(self._publisher.batch(paths))

    def runtime_status(self) -> dict:
        """读取普通服务的运行状态。"""
        return self._view.runtime_status()

    def _job(
        self, key: str, *, recovering: bool = False, agent: dict | None = None
    ) -> asyncio.Task[dict]:
        if self._closing:
            raise ValueError("系统正在关闭")
        self._check_agent(key, agent)
        if agent is not None:
            self.agents[key] = agent
            self.services[key] = self.services[self.agent_template]
        if key not in self.services:
            raise ValueError(f"未知服务：{key}")
        intent = self._intents.get(key)
        if intent is not None and intent.task is not None:
            return intent.task
        if intent is None or (not recovering and key not in self._running):
            intent = self._graph.intents[key] = StartIntent()
        task = asyncio.create_task(
            start_job(self, key, intent, recovering, agent), eager_start=False
        )
        # 客户端可能先放弃等待，后台恢复也没有等待者。
        task.add_done_callback(lambda job: None if job.cancelled() else job.exception())
        intent.task = task
        return task

    async def start(self, key: str) -> dict:
        """启动服务，重复请求复用同一个正在执行或退避的作业。"""
        return deepcopy(await asyncio.shield(self._job(key)))

    async def stop(self, key: str) -> dict:
        """停止当前服务并返回协议 v2 状态。"""
        return await self._stop_instance(key, runtime=True)

    async def set_boot_policy(self, key: str, enabled: bool) -> dict:
        """持久化下次开机选择并返回提交后的状态。"""
        async with self._lock:
            if self._closing:
                raise ValueError("系统正在关闭")
            self._check_agent(key, None)
            if self._policy is None:
                raise ValueError("当前实例没有开机策略库")
            changed = self._policy.set_enabled(key, enabled)
            return {**self._view.runtime(key), "changed": changed}

    async def _hook(
        self, key: str, action: str, arguments: dict, instance: Instance | None = None
    ) -> dict | None:
        scheme = self.services[key].lifecycle_scheme(action)
        if scheme is None:
            if instance is not None or action == "check_agent_start":
                raise ValueError(f"服务 {key} 缺少管理动作 {action}")
            return None if action in ("admit", "admit_executor") else {}
        result = await self.client.call(
            (instance or self._running[key]).handles[scheme], action, arguments
        )
        return check_receipt(key, self.services[key], scheme, action, arguments, result)

    async def _bind(self, instance: Instance, path: str, scope: str, target: dict) -> None:
        instance.bound.append((path, scope))
        await self.client.call(
            self.namespace, "bind", {"path": path, "target": target, "scope": scope}
        )

    def _check_agent(self, key: str, identity: dict | None) -> None:
        if identity is None:
            if key == self.agent_template or key.startswith("project-agent:"):
                raise ValueError("Project Agent 须使用受信项目入口")
        elif self.agent_template is None or agent_key(identity) != key:
            raise ValueError("Agent 服务与启动身份不匹配")
        elif self.agents.get(key, identity) != identity:
            raise ValueError("Agent 已登记到其他 Project")

    async def project_agent(self, action: str, identity: dict) -> dict:
        """先持久化意图，再由对应实例独立启动或停止。"""
        if self.agent_template is None or self.agent_intents is None:
            raise ValueError("发行版没有声明 Project Agent 启动模板")
        if action not in ("start", "stop", "status"):
            raise ValueError("Project Agent 控制请求无效")
        key = agent_key(identity)
        identity = identity.copy()
        if action == "status":
            return self._view.agent(key, identity)
        self._check_agent(key, identity)
        if self._closing:
            raise ValueError("系统正在关闭")
        running = action == "start"
        changed = self.agent_intents.set_running(identity, running)
        self.agent_recovery.pop(key, None)
        result = await (self.enable if running else self.disable)(key, agent=identity)
        return {
            **result,
            "desired_state": "running" if running else "stopped",
            "changed": changed or result["changed"],
        }

    def project_agent_statuses(self, project: str, agent_ids: list[str]) -> dict:
        """只返回一页 Agent 的阶段、意图和恢复状态。"""
        if not isinstance(agent_ids, list) or not 1 <= len(agent_ids) <= 20:
            raise ValueError("Project Agent 控制请求无效")
        return self._view.project_agent_statuses(project, agent_ids)

    async def _restore_agents(self, subject: str) -> None:
        if self.agent_intents is None:
            return
        for identity in self.agent_intents.running():
            if self._closing:
                return
            if not self.agent_intents.is_running(identity):
                continue
            key = agent_key(identity)
            try:
                permission = await self._hook(subject, "check_agent_start", identity)
                if (
                    self._closing
                    or not self.agent_intents.is_running(identity)
                    or key in self.agents
                ):
                    continue
                if permission.get("allowed") is True:
                    await self.enable(key, agent=identity)
                elif permission.get("recovery") in ("pause", "drop"):
                    self.agent_recovery[key] = permission["recovery"]
            except (ValueError, RuntimeError, OSError) as exc:
                if self.agent_intents.is_running(identity) and key not in self.agents:
                    self.failed.setdefault(key, str(exc) or type(exc).__name__)

    async def enable(self, key: str, *, agent: dict | None = None, modern: bool = False) -> dict:
        """兼容原运行期启动入口，保持原有字段范围。"""
        if agent is not None:
            return deepcopy(await asyncio.shield(self._job(key, agent=agent.copy())))
        result = await self.start(key)
        fields = ("phase", "instance_id", "pid", "details", "error")
        if modern:
            fields += ("changed",)
        return {field: result[field] for field in fields}

    async def _activate(self, key: str, work: Reservation, agent: dict | None) -> None:
        status = await self._reconciliation.spawn(work.launch, work.generation, work.intent)
        async with self._lock:
            instance = self._graph.attach(work, status)
        await activate(self, key, self.services[key], instance, agent)

    async def _start_instance(
        self, key: str, *, intent: StartIntent, agent: dict | None = None, automatic: bool = False
    ) -> bool:
        graph = self._graph
        if stop := graph.stops.get(key):
            await asyncio.shield(stop)
        async with graph.operation_lock(key):
            intent.check(self, key)
            if key in self._reconciliation.pending:
                await self._reconciliation.refresh(key)
                if pending := self._reconciliation.pending.get(key):
                    raise RuntimeError(pending.diagnostic())
            if previous := graph.retryable_retirement(key):
                await remove(self, key, previous)
            async with self._lock:
                intent.check(self, key)
                if key in self._running and self._running[key].phase == "ready":
                    return False
                try:
                    work = graph.reserve(key, intent)
                except ValueError as exc:
                    if agent:
                        self.failed[key] = str(exc)
                    raise
                if agent is None:
                    self._desired[key] = "running"
                if automatic:
                    intent.recovery.attempts += 1
                work.operation = asyncio.create_task(
                    self._activate(key, work, agent), eager_start=False
                )
            try:
                async with asyncio.timeout_at(work.deadline):
                    await work.operation
                async with self._lock:
                    instance = graph.commit(work)
                    self.failed.pop(key, None)
                    self._publications.ready(key, instance)
                return True
            except (ValueError, RuntimeError, OSError, asyncio.CancelledError) as exc:
                self.failed[key] = str(exc) or (
                    "服务启动超时" if isinstance(exc, TimeoutError) else "服务启动已取消"
                )
                try:
                    if pending := self._reconciliation.pending.get(key):
                        self.failed[key] = pending.diagnostic()
                        if not self._closing and not isinstance(exc, ConnectionError):
                            await self._reconciliation.refresh(key)
                    if work.instance is not None and not self._closing:
                        await remove(self, key, work.instance)
                except (RuntimeError, OSError, ValueError, KeyError) as cleanup:
                    raise RuntimeError(
                        f"{key} 启动失败：{str(exc) or type(exc).__name__}，撤回失败："
                        f"{str(cleanup) or type(cleanup).__name__}"
                    ) from cleanup
                if (
                    isinstance(exc, asyncio.CancelledError)
                    and not asyncio.current_task().cancelling()
                ):
                    raise RuntimeError(f"服务启动已取消：{key}") from exc
                raise
            finally:
                graph.reservations.pop(key, None)

    @staticmethod
    def _lost(domain: dict) -> bool:
        return domain["reaped"] or domain["state"] == "failed"

    async def disable(self, key: str, *, agent: dict | None = None, modern: bool = False) -> dict:
        """兼容旧接口的 disabled 阶段和可选 changed 字段。"""
        return await self._stop_instance(key, agent=agent, modern=modern)

    async def _stop_instance(
        self, key: str, *, agent: dict | None = None, modern: bool = False, runtime: bool = False
    ) -> dict:
        graph = self._graph
        async with self._lock:
            if self._closing:
                raise ValueError("系统正在关闭")
            self._check_agent(key, agent)
            if agent is not None and key not in self.services:
                return self._view.status(key, changed=self.failed.pop(key, None) is not None)
            if key not in self.services:
                raise ValueError(f"未知服务：{key}")
            graph.check_stop(key, set(self._reconciliation.pending))
            if agent is None:
                self._desired[key] = "stopped"
            graph.invalidate(key)
            task = graph.stops.get(key)
            if task is None:
                changed = key in self._running or key in self.failed or key in graph.reservations
                task = asyncio.create_task(self._finish_stop(key, changed), eager_start=False)
                task.add_done_callback(lambda job: None if job.cancelled() else job.exception())
                graph.stops[key] = task
        status, current, changed = await asyncio.shield(task)
        if runtime:
            return {**deepcopy(current), "changed": changed}
        return {**deepcopy(status), **({"changed": changed} if agent or modern else {})}

    async def _finish_stop(self, key: str, changed: bool) -> tuple[dict, dict | None, bool]:
        try:
            async with self._graph.operation_lock(key):
                if key in self._reconciliation.pending:
                    await self._reconciliation.refresh(key)
                    if pending := self._reconciliation.pending.get(key):
                        raise RuntimeError(pending.diagnostic())
                if instance := self._running.get(key):
                    await remove(self, key, instance)
                self.failed.pop(key, None)
                # 项目归属继续用于拒绝跨项目请求。排队重启已重新登记意图，仍需模板。
                if key in self.agents and key not in self._intents:
                    self.services.pop(key, None)
        except (ValueError, RuntimeError, OSError) as exc:
            self.failed[key] = str(exc)
            raise
        finally:
            del self._graph.stops[key]
        # 同一事件循环时点固定回包。等待者恢复时可能已经有新一代启动。
        current = None if key in self.agents else self._view.runtime(key)
        return self._view.status(key), current, changed

    async def watch(self) -> None:
        """从引导起监督命名根，就绪后按快照核对启动与退出。"""
        await self._reconciliation.watch()

    def begin_shutdown(self) -> None:
        """在首次等待排空前关闭入口，唤醒退避并使尚未提交的启动失效。"""
        self._graph.begin_shutdown()
        self._publications.freeze()

    async def wait_for_reconciliation(self) -> None:
        """关闭入口后等待已在处理的监督快照结算。"""
        async with self._reconciliation.applying:
            pass

    async def shutdown(self, *, disconnected: bool = False) -> list[str]:
        """按依赖反序收束，结束后不遗留本地启动等待任务。"""
        self.begin_shutdown()
        try:
            return await shutdown(self, disconnected=disconnected)
        finally:
            await self._reconciliation.close_requests()
            await self._publications.close()
