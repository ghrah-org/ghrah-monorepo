# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0


"""服务状态的公开投影，只复制可返回给调用者的数据。"""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from typing import TYPE_CHECKING

from .project_agent import agent_key
from .recovery import Recovery

if TYPE_CHECKING:
    from .services import ServiceManager


@dataclass(frozen=True, slots=True)
class ServiceSnapshot:
    """同一时点的受管实例数及旧管理协议使用的服务视图。"""

    count: int
    services: dict


class ServiceStatus:
    """在同一事件循环时点读取实例、恢复和发布记录。"""

    def __init__(self, manager: ServiceManager) -> None:
        self.manager = manager

    def status(self, key: str, *, changed: bool | None = None) -> dict:
        """生成旧接口及项目入口共用的实例字段。"""
        instance = self.manager._running.get(key)
        phase = instance.phase if instance else "disabled"
        graph = self.manager._graph
        if key in graph.stops or (key in graph.retiring and instance is not None):
            phase = "stopping"
        elif key in graph.reservations:
            phase = "starting"
        elif key in self.manager.failed:
            phase = "failed"
        details = deepcopy(instance.ready) if instance else {}
        return {
            "phase": phase,
            "instance_id": details.get("instance_id", instance.domain_id) if instance else None,
            "pid": instance.status["pid"] if instance else None,
            "details": details,
            "error": self.manager.failed.get(key),
            **({"changed": changed} if changed is not None else {}),
        }

    def runtime(self, key: str) -> dict:
        """返回普通服务的 v2 状态。"""
        status = self.status(key)
        phase = status["phase"]
        if phase == "disabled":
            phase = "stopped"
        instance = self.manager._running.get(key)
        pending = (
            any(
                batch is not None and batch.requested and batch.receipt is None
                for batch in (instance.publication, instance.withdrawal)
            )
            if instance
            else False
        )
        enabled, source = (
            self.manager._policy.status(key)
            if self.manager._policy
            else (key in self.manager._enabled, "manifest")
        )
        recovery = intent.recovery if (intent := self.manager._intents.get(key)) else None
        if (
            recovery is not None
            and recovery.next_at is not None
            and self.manager._desired.get(key) == "running"
        ):
            phase = "restart_wait"
        return {
            **status,
            **(recovery or Recovery()).snapshot(),
            **deepcopy(self.manager._publications.status(key)),
            "phase": phase,
            "enabled": enabled,
            "enabled_source": source,
            "desired_state": self.manager._desired.get(
                key, "running" if key in self.manager._enabled else "stopped"
            ),
            "publication_pending": pending,
        }

    def runtime_status(self) -> dict:
        """在事件循环的一次读取中复制一致的运行期状态。"""
        return {
            key: self.runtime(key)
            for key in self.manager.services
            if key != self.manager.agent_template and key not in self.manager.agents
        }

    def agent(self, key: str, identity: dict) -> dict:
        """读取动态实例及其持久意图。"""
        self.manager._check_agent(key, identity)
        running = self.manager.agent_intents.is_running(identity)
        return {
            **self.status(key),
            "desired_state": "running" if running else "stopped",
            "recovery": self.manager.agent_recovery.get(key),
        }

    def project_agent_statuses(self, project: str, agent_ids: list[str]) -> dict:
        """在同一次读取中返回项目内一页 Agent 的简要状态。"""
        if self.manager.agent_intents is None:
            raise ValueError("发行版没有声明 Project Agent 启动模板")
        result = {}
        for agent_id in agent_ids:
            identity = {"project_id": project, "agent_id": agent_id}
            status = self.agent(agent_key(identity), identity)
            result[agent_id] = {
                field: status[field] for field in ("phase", "desired_state", "recovery")
            }
        return result

    async def snapshot(self) -> ServiceSnapshot:
        """在变更边界读取服务状态及实例数量。"""
        async with self.manager._lock:
            services = {
                key: {**self.status(key), **deepcopy(self.manager._publications.status(key))}
                for key in self.manager.services
                if key != self.manager.agent_template
            }
            return ServiceSnapshot(len(self.manager._running), services)
