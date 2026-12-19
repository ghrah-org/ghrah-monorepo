# SPDX-License-Identifier: Apache-2.0
"""准备受管服务的精确实例和发布信息。"""

from __future__ import annotations

import asyncio
import secrets
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from ghrah_kernel.process_reconciliation import Launch, not_created

from .bindings import BindingBatch
from .manifest import AGENT_CONTRACT, NAMESPACE_CONTRACT, SCOPE, Service

if TYPE_CHECKING:
    from .services import ServiceManager

PROJECT_MODEL_CONTRACT = "ghrah.project-agent-model/v1"


@dataclass(slots=True)
class Admission:
    """记录已接纳或仍可能生效的具体调用，撤回只发往原宿主。"""

    service: str
    host: Instance
    action: str
    uncertain: bool = False


@dataclass(slots=True)
class Instance:
    """一次受管启动的精确内核实例和已完成的装配步骤。"""

    status: dict
    handles: dict[str, str] = field(default_factory=dict)
    admissions: list[Admission] = field(default_factory=list)
    withdrawals: list[asyncio.Task[bool]] = field(default_factory=list)
    bound: list[tuple[str, str]] = field(default_factory=list)
    publication: BindingBatch | None = None
    withdrawal: BindingBatch | None = None
    ready: dict = field(default_factory=dict)
    phase: str = "starting"
    generation: int = 0

    @property
    def launch(self) -> Launch:
        """返回创建此域时的完整启动身份。"""
        return Launch(self.status["service_key"], self.status["spawn_key"])

    def matches(self, domain: dict) -> bool:
        """同一服务旧代次的域不能提供当前实例的证据。"""
        return self.domain_id == domain["domain_id"] and self.launch == Launch(
            domain["service_key"], domain["spawn_key"]
        )

    @property
    def domain_id(self) -> str:
        """返回本实例的内核标识。"""
        return self.status["domain_id"]

    def admission(self, service: str) -> dict:
        """导出管理器核定的服务、内核域和启动代次。"""
        return {"service": service, "domain_id": self.domain_id, "generation": self.generation}


def _agent_host(service: Service) -> bool:
    return any(
        spec["contract"] == AGENT_CONTRACT and "admit" in spec["actions"]
        for spec in service.schemes
    )


async def _admit(
    manager: ServiceManager,
    key: str,
    instance: Instance,
    dependency: str,
    action: str,
    payload: dict,
) -> None:
    manager._graph.check(key)
    host = manager._running[dependency]
    try:
        receipt = await manager._hook(dependency, action, payload)
    except (ValueError, RuntimeError, OSError, asyncio.CancelledError) as exc:
        # 未派发或明确无效果的失败无需补偿。回执未知时按原域和代次幂等撤回。
        if not not_created(exc):
            instance.admissions.append(Admission(dependency, host, action, uncertain=True))
        raise
    if receipt is not None:
        instance.admissions.append(Admission(dependency, host, action))


async def activate(
    manager: ServiceManager, key: str, service: Service, instance: Instance, agent: dict | None
) -> None:
    """完成一次域登记、业务就绪和有条件的命名发布。"""
    record = await manager.client.register(instance.domain_id, service.schemes, "initial")
    instance.handles = record["scheme_handles"]
    manager._graph.check(key)
    for scheme in service.schemes:
        if scheme["contract"] == NAMESPACE_CONTRACT:
            manager.namespace = instance.handles[scheme["name"]]
            manager._publisher.handle = manager.namespace
    identity = {**agent, "instance_id": secrets.token_hex(16)} if agent else {}
    instance.ready = await manager._hook(key, "ready", identity)
    manager._graph.check(key)
    if agent and any(instance.ready.get(field) != value for field, value in identity.items()):
        raise RuntimeError("Agent 就绪回执与启动身份不一致")
    model_binding = {}
    if agent:
        model_scheme = next(
            (
                spec["name"]
                for spec in service.schemes
                if spec["contract"] == PROJECT_MODEL_CONTRACT
            ),
            None,
        )
        if model_scheme is not None:
            path = f"/scheme/agent-model/{identity['instance_id']}"
            target = {
                **record["scheme_refs"][model_scheme],
                "namespace_id": SCOPE,
            }
            await manager._bind(instance, path, SCOPE, target)
            model_binding = {"model_path": path}
    core_agent_hosts = {
        dependency
        for dependency in service.dependencies
        if agent and _agent_host(manager.services[dependency])
    }
    # Core 接纳后会立即领取轮次，工具宿主须先收到 Init 核定的实例归属。
    for dependency in sorted(service.dependencies, key=core_agent_hosts.__contains__):
        if dependency in core_agent_hosts:
            admission = {
                "domain_id": instance.domain_id,
                "agent_id": identity["agent_id"],
                "instance_id": identity["instance_id"],
                "config_revision": instance.ready.get("config_revision"),
                **model_binding,
            }
        else:
            admission = {
                "service": key,
                "domain_id": instance.domain_id,
                **identity,
                **({"config_revision": instance.ready.get("config_revision")} if agent else {}),
            }
        await _admit(manager, key, instance, dependency, "admit", admission)
        await _admit(manager, key, instance, dependency, "admit_executor", instance.admission(key))
    manager._graph.check(key)
    if service.bindings:
        targets = {
            item.path: {
                **record["scheme_refs"][item.scheme],
                "namespace_id": item.namespace,
            }
            for item in service.bindings
        }
        instance.publication = manager._publisher.batch(targets)
        await manager._publisher.commit(
            instance.publication, ensure_current=lambda: manager._graph.check(key)
        )
        manager._graph.check(key)
    # 仍有独立业务用途的 publish 和未迁移的源码夹具沿用原生命周期。
    if service.observer_target is None:
        await manager._hook(key, "publish", {})
    manager._graph.check(key)


async def withdraw_admissions(manager: ServiceManager, key: str, instance: Instance) -> list[str]:
    """撤回依赖方的实例接纳并收集失败，随后仍可回收本域。"""
    errors = []
    identity = manager.agents.get(key)
    withdrawal = {"domain_id": instance.domain_id}
    if identity and "instance_id" in instance.ready:
        withdrawal.update(identity, instance_id=instance.ready["instance_id"])
    for admission in reversed(instance.admissions.copy()):
        dependency = admission.service
        if (
            manager._running.get(dependency) is not admission.host
            or admission.host.status["reaped"]
        ):
            instance.admissions.remove(admission)
            continue
        action = "withdraw"
        target = withdrawal
        if admission.action == "admit_executor":
            action = "withdraw_executor"
            target = instance.admission(key)
        elif _agent_host(manager.services[dependency]):
            target = {
                field: value
                for field, value in withdrawal.items()
                if field in ("domain_id", "agent_id", "instance_id")
            }
        try:
            await manager._hook(dependency, action, target)
        except (ValueError, RuntimeError, OSError) as exc:
            errors.append(str(exc))
        else:
            instance.admissions.remove(admission)
    return errors
