# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""服务期望状态、启动发布与退出收束。"""

import asyncio
import secrets
from copy import deepcopy
from dataclasses import dataclass
from itertools import count

from ghrah_kernel.client import RemoteError
from ghrah_kernel.kernel_client import KernelClient

from .activation import Instance, activate, withdraw_admissions
from .agent_intents import AgentIntents
from .bindings import BindingPublisher, PublicationConflictError
from .manifest import Service
from .observer_publication import ServicePublications
from .recovery import Recovery, retryable, start_job
from .service_policy import BootPolicy
from .timeout_policy import acknowledge_timeouts, finish_timeouts


@dataclass(frozen=True, slots=True)
class ServiceSnapshot:
    """同一时点的受管实例数及旧管理协议使用的服务视图。"""

    count: int
    services: dict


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
        self._starts: dict[str, asyncio.Task] = {}
        self._activation: dict[str, asyncio.Task] = {}
        self._unconfirmed: set[str] = set()
        self._recovery: dict[str, Recovery] = {}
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
        by_id = {
            record["domain_id"]: record
            for record in (await self.client.process_snapshot())["domains"]
        }
        for key in initial:
            instance = self._running[key]
            domain = by_id.get(instance.domain_id)
            if domain is None or self._lost(domain):
                raise RuntimeError(f"引导服务在系统就绪前退出：{key}")
        self._booting = False

    async def snapshot(self) -> ServiceSnapshot:
        """在变更边界读取服务状态及实例数量。"""
        async with self._lock:
            services = {
                key: {**self._status(key), **self._publications.status(key)}
                for key in self.services
                if key != self.agent_template
            }
            return ServiceSnapshot(len(self._running), deepcopy(services))

    async def _reserve_paths(self) -> None:
        for service in self.services.values():
            paths = {
                item.path: None
                for item in service.bindings
                if item.path not in self._publisher.revisions
            }
            if paths:
                await self._publisher.commit(self._publisher.batch(paths))

    def _runtime_status(self, key: str) -> dict:
        status = self._status(key)
        phase = status["phase"]
        if key in self._starting:
            phase = "starting"
        elif phase == "disabled":
            phase = "stopped"
        instance = self._running.get(key)
        pending = (
            any(
                batch is not None and batch.requested and batch.receipt is None
                for batch in (instance.publication, instance.withdrawal)
            )
            if instance
            else False
        )
        enabled, source = (
            self._policy.status(key) if self._policy else (key in self._enabled, "manifest")
        )
        recovery = self._recovery.get(key)
        if (
            recovery is not None
            and recovery.next_at is not None
            and self._desired.get(key) == "running"
        ):
            phase = "restart_wait"
        return {
            **status,
            **(recovery or Recovery()).snapshot(),
            **self._publications.status(key),
            "phase": phase,
            "enabled": enabled,
            "enabled_source": source,
            "desired_state": self._desired.get(
                key, "running" if key in self._enabled else "stopped"
            ),
            "publication_pending": pending,
        }

    def runtime_status(self) -> dict:
        """在事件循环的一次读取中复制一致的运行期状态。"""
        return deepcopy(
            {
                key: self._runtime_status(key)
                for key in self.services
                if key != self.agent_template and key not in self.agents
            }
        )

    def _job(self, key: str, *, recovering: bool = False) -> asyncio.Task:
        if key not in self._starts:
            task = asyncio.create_task(start_job(self, key, recovering))
            # 客户端可能先放弃等待，后台恢复也没有等待者。
            task.add_done_callback(lambda job: None if job.cancelled() else job.exception())
            self._starts[key] = task
        return self._starts[key]

    async def start(self, key: str) -> dict:
        """启动服务，重复请求复用同一个正在执行或退避的作业。"""
        return await asyncio.shield(self._job(key))

    async def stop(self, key: str) -> dict:
        """停止当前服务并返回协议 v2 状态。"""
        result = await self.disable(key, modern=True)
        return {**self._runtime_status(key), "changed": result["changed"]}

    async def set_boot_policy(self, key: str, enabled: bool) -> dict:
        """持久化下次开机选择并返回提交后的状态。"""
        async with self._lock:
            if self._closing:
                raise ValueError("系统正在关闭")
            if self._policy is None:
                raise ValueError("当前实例没有开机策略库")
            changed = self._policy.set_enabled(key, enabled)
            return {**self._runtime_status(key), "changed": changed}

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
        key = "project-agent:" + identity["agent_id"]
        if action == "status":
            return self._agent_status(key, identity)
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

    def _agent_status(self, key: str, identity: dict) -> dict:
        self._check_agent(key, identity)
        running = self.agent_intents.is_running(identity)
        return {
            **self._status(key),
            "desired_state": "running" if running else "stopped",
            "recovery": self.agent_recovery.get(key),
        }

    def project_agent_statuses(self, project: str, agent_ids: list[str]) -> dict:
        """在同一次读取中返回项目内一页 Agent 的简要状态。"""
        if self.agent_intents is None:
            raise ValueError("发行版没有声明 Project Agent 启动模板")
        result = {}
        for agent_id in agent_ids:
            status = self._agent_status(
                "project-agent:" + agent_id, {"project_id": project, "agent_id": agent_id}
            )
            result[agent_id] = {
                field: status[field] for field in ("phase", "desired_state", "recovery")
            }
        return result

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

    def _status(self, key: str, *, changed: bool | None = None) -> dict:
        instance = self._running.get(key)
        phase = instance.phase if instance else "disabled"
        if key in self.failed and not (self._lock.locked() and phase in ("starting", "stopping")):
            phase = "failed"
        return {
            "phase": phase,
            "instance_id": (
                instance.ready.get("instance_id", instance.domain_id) if instance else None
            ),
            "pid": instance.status["pid"] if instance else None,
            "details": instance.ready if instance else {},
            "error": self.failed.get(key),
            **({"changed": changed} if changed is not None else {}),
        }

    async def enable(
        self, key: str, *, agent: dict | None = None, modern: bool = False, automatic: bool = False
    ) -> dict:
        """启动许可中的服务，完成就绪检查和发布。"""
        async with self._lock:
            if self._closing:
                raise ValueError("系统正在关闭")
            self._check_agent(key, agent)
            if automatic:
                self._check_start_intent(key)
            if key in self._unconfirmed:
                raise RuntimeError(f"上一启动请求结果仍无法确认：{key}")
            if agent is not None:
                self.agents[key] = agent
                self.services[key] = self.services[self.agent_template]
            if key not in self.services:
                raise ValueError(f"未知服务：{key}")
            if key in self._running:
                if self._running[key].phase == "ready":
                    return self._status(key, changed=False if agent or modern else None)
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
                self._recovery[key].attempts += 1
            spawn = asyncio.create_task(
                self.client.spawn(
                    key, service.launch.kind, spawn_key=spawn_key, entry_key=service.launch.key
                )
            )
            try:
                async with asyncio.timeout(service.start_policy.timeout_ms / 1000):
                    instance = Instance(await asyncio.shield(spawn), generation=generation)
                    self._running[key] = instance
                    operation = asyncio.create_task(activate(self, key, service, instance, agent))
                    self._activation[key] = operation
                    await operation
            except (ValueError, RuntimeError, OSError, asyncio.CancelledError) as exc:
                self.failed[key] = str(exc) or (
                    "服务启动超时" if isinstance(exc, TimeoutError) else "服务启动已取消"
                )
                if instance is None:
                    await self._recover_spawn(key, spawn_key, spawn, generation)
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
            return self._status(key, changed=True if agent or modern else None)

    async def _recover_spawn(
        self, key: str, spawn_key: str, spawn: asyncio.Task, generation: int
    ) -> None:
        try:
            async with asyncio.timeout(2):
                self._running[key] = Instance(await asyncio.shield(spawn), generation=generation)
        except (ValueError, RuntimeError, OSError) as exc:
            if retryable(exc):
                spawn.add_done_callback(lambda task: None if task.cancelled() else task.exception())
                try:
                    async with asyncio.timeout(2):
                        domains = (await self.client.process_snapshot())["domains"]
                except RuntimeError, OSError:
                    domains = []
                if domain := next(
                    (item for item in domains if item["spawn_key"] == spawn_key), None
                ):
                    self._running[key] = Instance(domain, generation=generation)
                else:
                    # 无法确定请求是否创建了域，保留停机收尾责任并拒绝创建替代。
                    self._unconfirmed.add(key)
                    self.failed[key] = f"无法确认启动操作：{key}：{exc}"

    @staticmethod
    def _lost(domain: dict) -> bool:
        return domain["reaped"] or domain["state"] == "failed"

    def _check_start_intent(self, key: str) -> None:
        if self._closing or self._desired.get(key) == "stopped":
            raise RuntimeError(f"服务启动已取消：{key}")

    async def disable(self, key: str, *, agent: dict | None = None, modern: bool = False) -> dict:
        """撤回发布并回收实例，拒绝仍有运行中依赖者的操作。"""
        if agent is None and key in self._starting and key != self._names:
            self._desired[key] = "stopped"
            if operation := self._activation.get(key):
                if not operation.done():
                    operation.cancel()
        async with self._lock:
            if self._closing:
                raise ValueError("系统正在关闭")
            self._check_agent(key, agent)
            if agent is not None and key not in self.agents:
                return self._status(key, changed=self.failed.pop(key, None) is not None)
            if key not in self.services:
                raise ValueError(f"未知服务：{key}")
            if key == self._names:
                raise ValueError("运行期禁止单独停止命名根")
            dependents = [name for name in self._running if key in self.services[name].dependencies]
            if dependents:
                raise ValueError(f"{key} 仍有运行中的依赖者：{', '.join(dependents)}")
            if agent is None:
                self._desired[key] = "stopped"
                if (recovery := self._recovery.get(key)) and recovery.wake is not None:
                    recovery.wake.set()
            changed = key in self._running or key in self.failed
            if key in self._running:
                try:
                    await self._remove(key)
                except (RuntimeError, OSError) as exc:
                    self.failed[key] = str(exc)
                    raise
            self.failed.pop(key, None)
            return self._status(key, changed=changed if agent or modern else None)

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
        self._publications.retire(key, instance)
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
            instance.status = await self.client.kill(instance.domain_id)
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
        del self._running[key]
        if errors:
            raise RuntimeError("；".join(errors))

    def _check_names_exit(self, domain: dict) -> None:
        if self._lost(domain):
            self._closing = True
            raise RuntimeError(
                f"命名根意外退出：{self._names}，域 {domain['domain_id']}，"
                f"退出码 {domain['exit_code']}"
            )

    async def watch(self) -> None:
        """从引导起监督命名根，就绪后归并普通服务退出。"""
        while not self._closing:
            try:
                await self.client.wait_supervision(timeout_ms=200)
            except RemoteError as exc:
                if exc.code != "WAIT_TIMEOUT":
                    raise
            if self._closing:
                return
            try:
                snapshot = await self.client.process_snapshot()
            except RemoteError as exc:
                if exc.code != "WAIT_TIMEOUT":
                    raise
                # 内核被慢速启动短暂阻塞时快照只会在等待预算内超时，调用仍在执行；
                # 这不是监督失败，下一轮循环重新观察即可。
                continue
            by_id = {domain["domain_id"]: domain for domain in snapshot["domains"]}
            # 就绪钩子可能占着锁，命名根退出须能打断正在执行的引导。
            root = self._running.get(self._names)
            if root is not None and root.domain_id in by_id:
                self._check_names_exit(by_id[root.domain_id])
            # 通知可能溢出。引导期间或最后一个服务退出后仍以快照核对待办。
            await acknowledge_timeouts(
                self.client, snapshot["policy_requests"], by_id, self._running, self._desired
            )
            if self._booting:
                continue
            async with self._lock:
                if self._closing:
                    return
                retired = set()
                recoverable = set()
                for key, instance in self._running.items():
                    domain = by_id.get(instance.domain_id)
                    if domain is None or (
                        not self._lost(domain)
                        and retired.isdisjoint(self.services[key].dependencies)
                    ):
                        continue
                    instance.status = domain
                    if self._lost(domain):
                        code = domain["exit_code"]
                        self.failed[key] = (
                            f"服务意外退出，退出码 {code}" if domain["reaped"] else "服务端点断开"
                        )
                        if code != 0 and retired.isdisjoint(self.services[key].dependencies):
                            recoverable.add(key)
                    else:
                        self.failed[key] = "服务就绪依赖已退出"
                    retired.add(key)
                for key in reversed(self._running.copy()):
                    if key not in retired:
                        continue
                    instance = self._running[key]
                    try:
                        await self._remove(key)
                    except (RuntimeError, OSError) as exc:
                        if key in self._running:
                            raise
                        self.failed[key] += f"，撤回反馈：{exc}"
                    if (
                        key in recoverable
                        and instance.status["exit_code"] != 0
                        and self._desired.get(key) == "running"
                    ):
                        policy = self.services[key].start_policy
                        if policy.max_attempts:
                            recovery = self._recovery.setdefault(key, Recovery())
                            recovery.mark_failure(policy, self.failed[key])
                            if recovery.attempts < policy.max_attempts:
                                self._job(key, recovering=True)

    async def shutdown(self) -> list[str]:
        """按成功启动的反序收束所有服务。"""
        self._closing = True
        await self._publications.close()
        for recovery in self._recovery.values():
            if recovery.wake is not None:
                recovery.wake.set()
        for operation in self._activation.values():
            if not operation.done():
                operation.cancel()
        async with self._lock:
            if self._running:
                snapshot = await self.client.process_snapshot()
                by_id = {domain["domain_id"]: domain for domain in snapshot["domains"]}
                for instance in self._running.values():
                    instance.status = by_id[instance.domain_id]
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
            await finish_timeouts(self.client)
            if errors:
                raise RuntimeError("；".join(errors))
            return stopped
