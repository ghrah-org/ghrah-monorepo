# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""执行期服务表：一次调用除参数与身份以外的全部依赖。

服务表是执行上下文的唯一形态。新增一种依赖时，做法是**加一个服务键、改
装配处**，而不是给调用对象加属性；这样业务字段不会随着功能演进不断膨胀。

本模块同时提供 :func:`build_execution_services`：所有执行入口（Agent 直接
执行、LLM tool-call、Hook、显式 ``execute_ability`` 命令）都经它组装服务表，
避免各入口各拼一份、语义悄悄漂移。
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, cast

from ghrah_core.legacy.ability.execution.loop_data import LoopData

if TYPE_CHECKING:
    from ghrah_core.legacy.core.supervisor_protocol import SupervisorProtocol
    from ghrah_core.legacy.core.window_protocol import ContextManagerProtocol

__all__ = [
    "ABILITY_CONTENT",
    "CONTEXT_MANAGER",
    "LOOP",
    "MANIFEST_STORE",
    "MCP_RUNTIME",
    "HOST_COMMAND_PORT",
    "MESSAGE_FACTORY",
    "SUPERVISOR",
    "TOOL_SURFACE",
    "ExecutionServices",
    "ServiceKey",
]


@dataclass(frozen=True)
class ServiceKey[T]:
    """Typed key for values stored in ExecutionServices."""

    name: str
    service_type: type[Any] | tuple[type[Any], ...] = object


class ExecutionServices:
    """Mutable registry for services used during ability execution."""

    def __init__(
        self,
        initial: Mapping[ServiceKey[Any] | str, Any] | None = None,
    ) -> None:
        self._services: dict[str, Any] = {}
        if initial is not None:
            for key, value in initial.items():
                self.set(key, value)

    def get[T](self, key: ServiceKey[T], default: T | None = None) -> T | None:
        """Return a service by key, or default if it has not been set."""

        return cast(T | None, self._services.get(key.name, default))

    def require[T](self, key: ServiceKey[T]) -> T:
        """Return a required service or raise a clear error."""

        if key.name not in self._services or self._services[key.name] is None:
            raise RuntimeError(f"Required execution service '{key.name}' is not set.")
        return cast(T, self._services[key.name])

    def set[T](self, key: ServiceKey[T] | str, value: T) -> None:
        """Set a service by typed key or raw string name."""

        name = key.name if isinstance(key, ServiceKey) else key
        self._services[name] = value

    def snapshot(self) -> dict[str, Any]:
        """Return a shallow snapshot of registered services."""

        return dict(self._services)


CONTEXT_MANAGER: ServiceKey[ContextManagerProtocol] = ServiceKey("context_manager")
SUPERVISOR: ServiceKey[SupervisorProtocol] = ServiceKey("supervisor")
# Agent 循环数据（llm_response / response / 上次动作结果）；
# 只由执行器以快照方式提供，不进调用对象。
LOOP: ServiceKey[LoopData] = ServiceKey("loop", LoopData)
# duck-typed ManifestStoreProtocol（load_agent/list_agents）；
# None = 未接线（manifest 类工具须显式 FAILURE 指路，绝不猜测）。
MANIFEST_STORE = ServiceKey[Any]("manifest_store")
# duck-typed McpRuntime（activate/deactivate/call/close）；
# None = 未接线（MCP 类工具须显式 FAILURE 指路，绝不猜测可用性）。
MCP_RUNTIME = ServiceKey[Any]("mcp_runtime")
# 获授内容读取服务（正文/附件）；None = 未接线（内容类工具显式报缺席）。
ABILITY_CONTENT = ServiceKey[Any]("ability_content")
TOOL_SURFACE = ServiceKey[Any]("tool_surface")
# duck-typed MessageFactory（策略构造消息用）；None = 未接线。
MESSAGE_FACTORY = ServiceKey[Any]("message_factory")
# duck-typed ScopedHostCommandPort；None = standalone / 未授权本成员。
HOST_COMMAND_PORT = ServiceKey[Any]("host_command_port")
