# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""服务期望状态、启动发布与退出收束。"""

import asyncio
import secrets
from copy import deepcopy
from itertools import count

from ghrah_kernel.client import RemoteError
from ghrah_kernel.kernel_client import KernelClient
from ghrah_kernel.process_reconciliation import Launch, supervision_snapshot

from .activation import Instance, activate, withdraw_admissions
from .agent_intents import AgentIntents
from .bindings import BindingPublisher, PublicationConflictError
from .manifest import Service
from .observer_publication import ServicePublications
from .reconciliation import Reconciliation
from .recovery import StartIntent, start_job
from .service_policy import BootPolicy
from .service_status import ServiceSnapshot, ServiceStatus
from .timeout_policy import finish_timeouts


class ServiceManager:
    """串行变更本地服务图，并使用 Kernel 事实确认执行结果。"""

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
        self.agent_commands = asyncio.Lock()
        self.agent_recovery: dict[str, str] = {}
        self.agents: dict[str, dict] = {}
        self._running: dict[str, Instance] = {}
        self._generations = count(1)
        self.failed: dict[str, str] = {}
        self._lock = asyncio.Lock()
        self.namespace: str | None = None
        self._publisher = BindingPublisher(client)
        self._enabled: set[str] = set()
        self._desired: dict[str, str] = {}
        self._starting: set[str] = set()
        self._intents: dict[str, StartIntent] = {}
        self._activation: dict[str, asyncio.Task] = {}
        self._reconciliation = Reconciliation(self)
        self._view = ServiceStatus(self)
        self._publications = ServicePublications(services, self._hook)
        self._booting = True
        self._closing = False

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
        async with self._lock:
            snapshot = await supervision_snapshot(self.client)
            await self._reconciliation.reconcile(snapshot)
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
        for service in self.services.values():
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

    def _job(self, key: str, *, recovering: bool = False) -> asyncio.Task[dict]:
        if self._closing:
            raise ValueError("系统正在关闭")
        self._check_agent(key, None)
        if key not in self.services:
            raise ValueError(f"未知服务：{key}")
        intent = self._intents.get(key)
        if intent is not None and intent.task is not None:
            return intent.task
        if intent is None or (not recovering and key not in self._running):
            intent = self._intents[key] = StartIntent()
        task = asyncio.create_task(start_job(self, key, intent, recovering), eager_start=False)
        # 客户端可能先放弃等待，后台恢复也没有等待者。
        task.add_done_callback(lambda job: None if job.cancelled() else job.exception())
        intent.task = task
        return task

    def _retire_intent(self, key: str) -> None:
        intent = self._intents.pop(key, None)
        if intent is not None and intent.recovery.wake is not None:
            intent.recovery.wake.set()

    async def start(self, key: str) -> dict:
        """启动服务，重复请求复用同一个正在执行或退避的作业。"""
        return deepcopy(await asyncio.shield(self._job(key)))

    async def stop(self, key: str) -> dict:
        """停止当前服务并返回协议 v2 状态。"""
        result = await self._stop_instance(key, modern=True)
        return {**self._view.runtime(key), "changed": result["changed"]}

    async def set_boot_policy(self, key: str, enabled: bool) -> dict:
        """持久化下次开机选择并返回提交后的状态。"""
        async with self._lock:
            if self._closing:
                raise ValueError("系统正在关闭")
            if self._policy is None:
                raise ValueError("当前实例没有开机策略库")
            changed = self._policy.set_enabled(key, enabled)
            return {**self._view.runtime(key), "changed": changed}

    async def _hook(
        self, key: str, action: str, arguments: dict, instance: Instance | None = None
    ) -> dict:
        scheme = self.services[key].lifecycle_scheme(action)
        if scheme is None:
            return {}
        result = await self.client.call(
            (instance or self._running[key]).handles[scheme], action, arguments
        )
        if not isinstance(result, dict):
            raise ValueError(f"服务生命周期回执不是对象：{key}/{action}")
        return result

    async def _bind(self, instance: Instance, path: str, scope: str, target: dict) -> None:
        instance.bound.append((path, scope))
        await self.client.call(
            self.namespace, "bind", {"path": path, "target": target, "scope": scope}
        )

    def _check_agent(self, key: str, identity: dict | None) -> None:
        if identity is None:
            if key == self.agent_template or key in self.agents:
                raise ValueError("Project Agent 须使用受信项目入口")
        elif self.agents.get(key, identity) != identity:
            raise ValueError("Agent 已登记到其他 Project")

    async def project_agent(self, action: str, identity: dict) -> dict:
        """串行处理期望状态和实际进程变更。"""
        if self.agent_template is None or self.agent_intents is None:
            raise ValueError("发行版没有声明 Project Agent 启动模板")
        identity = identity.copy()
        key = "project-agent:" + identity["agent_id"]
        if action == "status":
            return self._view.agent(key, identity)
        async with self.agent_commands:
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
        return self._view.project_agent_statuses(project, agent_ids)

    async def _restore_agents(self, subject: str) -> None:
        if self.agent_intents is None:
            return
        for identity in self.agent_intents.running():
            if self._closing:
                return
            async with self.agent_commands:
                if not self.agent_intents.is_running(identity):
                    continue
                key = "project-agent:" + identity["agent_id"]
                try:
                    permission = await self._hook(subject, "check_agent_start", identity)
                    if permission.get("allowed") is True:
                        await self.enable(key, agent=identity)
                    elif permission.get("recovery") in ("pause", "drop"):
                        self.agent_recovery[key] = permission["recovery"]
                except (ValueError, RuntimeError, OSError) as exc:
                    self.failed.setdefault(key, str(exc) or type(exc).__name__)

    async def enable(self, key: str, *, agent: dict | None = None, modern: bool = False) -> dict:
        """兼容原运行期启动入口，保持原有字段范围。"""
        if agent is not None:
            changed = await self._start_instance(key, agent=agent.copy())
            return self._view.status(key, changed=changed)
        result = await self.start(key)
        fields = ("phase", "instance_id", "pid", "details", "error")
        if modern:
            fields += ("changed",)
        return {field: result[field] for field in fields}

    async def _start_instance(
        self,
        key: str,
        *,
        agent: dict | None = None,
        intent: StartIntent | None = None,
        automatic: bool = False,
    ) -> bool:
        async with self._lock:
            if self._closing:
                raise ValueError("系统正在关闭")
            self._check_agent(key, agent)
            if intent is not None:
                intent.check(self, key)
            if automatic:
                self._check_start_intent(key)
            if key in self._reconciliation.pending:
                await self._reconciliation.refresh()
                if pending := self._reconciliation.pending.get(key):
                    raise RuntimeError(pending.diagnostic())
            if agent is not None:
                self.agents[key] = agent
                self.services[key] = self.services[self.agent_template]
            if key not in self.services:
                raise ValueError(f"未知服务：{key}")
            if key in self._running:
                if self._running[key].phase == "ready":
                    return False
                await self._remove(key)
            service = self.services[key]
            missing = {
                dependency
                for dependency in service.dependencies
                if dependency not in self._running or self._running[dependency].phase != "ready"
            }
            if missing:
                reason = f"缺少就绪依赖：{', '.join(sorted(missing))}"
                if agent:
                    self.failed[key] = reason
                raise ValueError(f"{key} {reason}")
            spawn_key = secrets.token_hex(16)
            generation = next(self._generations)
            instance = None
            if agent is None:
                self._desired[key] = "running"
                self._starting.add(key)
            if automatic:
                assert intent is not None
                intent.recovery.attempts += 1
            try:
                async with asyncio.timeout(service.start_policy.timeout_ms / 1000):
                    status = await self._reconciliation.spawn(
                        Launch(key, spawn_key), generation, intent
                    )
                    instance = Instance(status, generation=generation)
                    self._running[key] = instance
                    self._check_start_intent(key)
                    operation = asyncio.create_task(activate(self, key, service, instance, agent))
                    self._activation[key] = operation
                    await operation
                    self._check_start_intent(key)
            except (ValueError, RuntimeError, OSError, asyncio.CancelledError) as exc:
                self.failed[key] = str(exc) or (
                    "服务启动超时" if isinstance(exc, TimeoutError) else "服务启动已取消"
                )
                if pending := self._reconciliation.pending.get(key):
                    self.failed[key] = pending.diagnostic()
                    if not self._closing and not isinstance(exc, ConnectionError):
                        await self._reconciliation.refresh()
                if key in self._running and not self._closing:
                    await self._remove(key)
                if (
                    isinstance(exc, asyncio.CancelledError)
                    and not asyncio.current_task().cancelling()
                ):
                    raise RuntimeError(f"服务启动已取消：{key}") from exc
                raise
            finally:
                self._activation.pop(key, None)
                self._starting.discard(key)
            self.failed.pop(key, None)
            self._publications.ready(key, self._running[key])
            return True

    @staticmethod
    def _lost(domain: dict) -> bool:
        return domain["reaped"] or domain["state"] == "failed"

    def _check_start_intent(self, key: str) -> None:
        if self._closing or self._desired.get(key) == "stopped":
            raise RuntimeError(f"服务启动已取消：{key}")

    async def disable(self, key: str, *, agent: dict | None = None, modern: bool = False) -> dict:
        """兼容旧接口的 disabled 阶段和可选 changed 字段。"""
        return await self._stop_instance(key, agent=agent, modern=modern)

    async def _stop_instance(
        self, key: str, *, agent: dict | None = None, modern: bool = False
    ) -> dict:
        interrupted = agent is None and key in self._starting and key != self._names
        if interrupted:
            self._desired[key] = "stopped"
            self._retire_intent(key)
            self._reconciliation.interrupt(key)
            if operation := self._activation.get(key):
                if not operation.done():
                    operation.cancel()
        async with self._lock:
            if self._closing:
                raise ValueError("系统正在关闭")
            self._check_agent(key, agent)
            if agent is not None and key not in self.agents:
                return self._view.status(key, changed=self.failed.pop(key, None) is not None)
            if key not in self.services:
                raise ValueError(f"未知服务：{key}")
            if key == self._names:
                raise ValueError("运行期禁止单独停止命名根")
            dependents = [name for name in self._running if key in self.services[name].dependencies]
            if dependents:
                raise ValueError(f"{key} 仍有运行中的依赖者：{', '.join(dependents)}")
            if agent is None:
                self._desired[key] = "stopped"
                if not interrupted:
                    self._retire_intent(key)
            changed = key in self._running or key in self.failed
            if key in self._reconciliation.pending:
                await self._reconciliation.refresh()
                if pending := self._reconciliation.pending.get(key):
                    raise RuntimeError(pending.diagnostic())
            if key in self._running:
                try:
                    await self._remove(key)
                except (RuntimeError, OSError) as exc:
                    self.failed[key] = str(exc)
                    raise
            self.failed.pop(key, None)
            return self._view.status(key, changed=changed if agent or modern else None)

    async def _withdraw_paths(self, instance: Instance) -> None:
        if self._publisher.handle is None or instance.publication is None:
            return
        if instance.withdrawal is None:
            published = await self._publisher.cancel(instance.publication)
            if not published:
                return
            instance.withdrawal = self._publisher.batch(
                dict.fromkeys(published), revision=published, domain=instance.domain_id
            )
        try:
            await self._publisher.commit(instance.withdrawal)
        except PublicationConflictError:
            # 原域和修订已失效，旧实例的清理不能撤回后来发布的入口。
            pass

    async def _remove(self, key: str) -> None:
        instance = self._running[key]
        instance.phase = "stopping"
        withdrawals = self._publications.retire(key, instance)
        await self._withdraw_paths(instance)
        errors = await withdraw_admissions(self, key, instance)
        if self.namespace is not None:
            for path, scope in reversed(instance.bound):
                try:
                    await self.client.call(self.namespace, "unbind", {"path": path, "scope": scope})
                except (RuntimeError, OSError) as exc:
                    errors.append(str(exc))
        if not instance.status["reaped"]:
            try:
                await self.client.drain(instance.domain_id, timeout_ms=150)
            except RemoteError as exc:
                if exc.code != "STALE_REFERENCE":
                    errors.append(str(exc))
            instance.status = instance.launch.check(
                await self.client.kill(instance.domain_id), instance.domain_id
            )
        if not instance.status["reaped"]:
            raise RuntimeError(f"未确认服务退出：{key}")
        for handle in instance.handles.values():
            if handle == self.namespace:
                self.namespace = None
                self._publisher.handle = None
            try:
                await self.client.close(handle)
            except RemoteError as exc:
                if exc.code != "INVALID_HANDLE":
                    errors.append(str(exc))
        if self._reconciliation.exits.enabled and withdrawals:
            if not all(await asyncio.gather(*withdrawals)):
                errors.append(f"发布撤回未确认：{key}")
        del self._running[key]
        if errors:
            raise RuntimeError("；".join(errors))
        self._reconciliation.exits.cleaned(instance.launch, instance.status)

    async def watch(self) -> None:
        """从引导起监督命名根，就绪后按快照核对启动与退出。"""
        await self._reconciliation.watch()

    async def shutdown(self) -> list[str]:
        """停机结束后不遗留本地启动等待任务。"""
        try:
            return await self._shutdown()
        finally:
            await self._reconciliation.close_requests()

    async def _shutdown(self) -> list[str]:
        """按成功启动的反序收束所有服务。"""
        self._closing = True
        jobs = [intent.task for intent in self._intents.values() if intent.task is not None]
        for key in tuple(self._intents):
            self._retire_intent(key)
        for key in self._reconciliation.waiters:
            self._reconciliation.interrupt(key)
        for operation in self._activation.values():
            if not operation.done():
                operation.cancel()
        await self._publications.close()
        await asyncio.gather(*jobs, return_exceptions=True)
        async with self._lock:
            if self._reconciliation.pending:
                await self._reconciliation.refresh()
            if self._running:
                snapshot = await supervision_snapshot(self.client)
                by_id = {domain["domain_id"]: domain for domain in snapshot["domains"]}
                for instance in self._running.values():
                    instance.status = instance.launch.check(
                        by_id[instance.domain_id], instance.domain_id
                    )
                root = self._running.get(self._names)
                if root is not None and root.status["reaped"]:
                    self.namespace = None
                    self._publisher.handle = None
            errors = []
            stopped = []
            for key in reversed(self._running.copy()):
                try:
                    await self._remove(key)
                    stopped.append(key)
                except (RuntimeError, OSError) as exc:
                    errors.append(str(exc))
            if self._reconciliation.pending:
                requests = [item.request for item in self._reconciliation.pending.values()]
                await asyncio.wait(requests, timeout=0.25)
                await self._reconciliation.refresh()
                errors.extend(item.diagnostic() for item in self._reconciliation.pending.values())
            await finish_timeouts(self.client)
            await self._reconciliation.exits.finish()
            if errors:
                raise RuntimeError("；".join(errors))
            return stopped
