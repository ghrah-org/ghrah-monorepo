# SPDX-License-Identifier: Apache-2.0
"""准备受管服务的精确实例和发布信息。"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from ghrah_kernel.process_reconciliation import Launch, not_created

from .bindings import BindingBatch
from .manifest import NAMESPACE_CONTRACT, SCOPE, Service
from .project_agent import ProjectAgent

if TYPE_CHECKING:
    from .services import ServiceManager


@dataclass(slots=True)
class Admission:
    """记录已接纳或仍可能生效的具体调用，撤回只发往原宿主。"""

    service: str
    host: Instance
    action: str
    withdrawal: dict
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
    registration_pending: bool = False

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


async def _admit(
    manager: ServiceManager,
    key: str,
    instance: Instance,
    dependency: str,
    action: str,
    payload: dict,
    withdrawal: dict,
) -> None:
    manager._graph.check(key)
    host = manager._running[dependency]
    try:
        receipt = await manager._hook(dependency, action, payload)
    except (ValueError, RuntimeError, OSError, asyncio.CancelledError) as exc:
        # 未派发或明确无效果的失败无需补偿。回执未知时按原域和代次幂等撤回。
        if not not_created(exc):
            instance.admissions.append(
                Admission(dependency, host, action, withdrawal, uncertain=True)
            )
        raise
    if receipt is not None:
        instance.admissions.append(Admission(dependency, host, action, withdrawal))


async def activate(
    manager: ServiceManager, key: str, service: Service, instance: Instance, agent: dict | None
) -> None:
    """完成一次域登记、业务就绪和有条件的命名发布。"""
    instance.registration_pending = True
    record = await manager.client.register(instance.domain_id, service.schemes, "initial")
    instance.handles = record["scheme_handles"].copy()
    instance.registration_pending = False
    manager._graph.check(key)
    for scheme in service.schemes:
        if scheme["contract"] == NAMESPACE_CONTRACT:
            manager.namespace = instance.handles[scheme["name"]]
            manager._publisher.handle = manager.namespace
    project = ProjectAgent.create(key, agent) if agent is not None else None
    ready = await manager._hook(key, "ready", project.identity() if project else {})
    manager._graph.check(key)
    domain = instance.domain_id
    if project:
        revision = project.revision(ready)
        binding = project.model_binding(service, record, domain)
        path = None
        if binding:
            path, ref = binding
            await manager._bind(instance, path, SCOPE, {**ref, "namespace_id": SCOPE})
        steps = project.admissions(manager.services, key, domain, revision, path)
    else:
        steps = [
            (dep, {"service": key, "domain_id": domain}, {"domain_id": domain})
            for dep in service.dependencies
        ]
    instance.ready = ready
    for dependency, admission, withdrawal in steps:
        await _admit(manager, key, instance, dependency, "admit", admission, withdrawal)
        if dependency == service.executor_target:
            # 显式选择执行器发布时，由发布作业独占该目标的接纳代次。
            continue
        await _admit(
            manager,
            key,
            instance,
            dependency,
            "admit_executor",
            instance.admission(key),
            instance.admission(key),
        )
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


async def withdraw_admissions(manager: ServiceManager, instance: Instance) -> list[str]:
    """撤回依赖方的实例接纳并收集失败，随后仍可回收本域。"""
    errors = []
    for admission in reversed(instance.admissions.copy()):
        dependency = admission.service
        if (
            manager._running.get(dependency) is not admission.host
            or admission.host.status["reaped"]
        ):
            instance.admissions.remove(admission)
            continue
        action = "withdraw_executor" if admission.action == "admit_executor" else "withdraw"
        try:
            await manager._hook(dependency, action, admission.withdrawal.copy())
        except (ValueError, RuntimeError, OSError) as exc:
            errors.append(str(exc))
        else:
            instance.admissions.remove(admission)
    return errors
