# SPDX-License-Identifier: Apache-2.0
"""准备受管服务的精确实例和发布信息。"""

from __future__ import annotations

import secrets
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from .bindings import BindingBatch
from .manifest import NAMESPACE_CONTRACT, SCOPE, Service

if TYPE_CHECKING:
    from .services import ServiceManager

PROJECT_MODEL_CONTRACT = "ghrah.project-agent-model/v1"
PROJECT_CORE_AGENTS_CONTRACT = "ghrah.project-core-agents/v1"


@dataclass(slots=True)
class Instance:
    """一次受管启动的精确内核实例和已完成的装配步骤。"""

    status: dict
    handles: dict[str, str] = field(default_factory=dict)
    bound: list[tuple[str, str]] = field(default_factory=list)
    publication: BindingBatch | None = None
    withdrawal: BindingBatch | None = None
    ready: dict = field(default_factory=dict)
    phase: str = "starting"

    @property
    def domain_id(self) -> str:
        """返回本实例的内核标识。"""
        return self.status["domain_id"]


async def activate(
    manager: ServiceManager, key: str, service: Service, instance: Instance, agent: dict | None
) -> None:
    """完成一次域登记、业务就绪和有条件的命名发布。"""
    record = await manager.client.register(instance.domain_id, service.schemes, "initial")
    instance.handles = record["scheme_handles"]
    for scheme in service.schemes:
        if scheme["contract"] == NAMESPACE_CONTRACT:
            manager.namespace = instance.handles[scheme["name"]]
            manager._publisher.handle = manager.namespace
    identity = {**agent, "instance_id": secrets.token_hex(16)} if agent else {}
    instance.ready = await manager._hook(key, "ready", identity)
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
    for dependency in service.dependencies:
        core_agents = any(
            spec["contract"] == PROJECT_CORE_AGENTS_CONTRACT
            for spec in manager.services[dependency].schemes
        )
        await manager._hook(
            dependency,
            "admit",
            {
                "service": key,
                "domain_id": instance.domain_id,
                **identity,
                **(model_binding if core_agents else {}),
                **({"config_revision": instance.ready.get("config_revision")} if agent else {}),
            },
        )
    manager._check_start_intent(key)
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
            instance.publication, ensure_current=lambda: manager._check_start_intent(key)
        )
        manager._check_start_intent(key)
    # 仍有独立业务用途的 publish 和未迁移的源码夹具沿用原生命周期。
    if service.observer_target is None:
        await manager._hook(key, "publish", {})
    manager._check_start_intent(key)
    instance.phase = "ready"
