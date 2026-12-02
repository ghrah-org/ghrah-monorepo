# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""CoreClusterRegistry — cluster = CoreUnit 实例（进程内注册表）。

取代旧 ``ClusterTransportManager``（per-cluster WS transport 句柄管理）：
``ensure_cluster(cluster_id)`` 在 Ouroboros ctx 上**运行时挂载**一个
CoreUnit 实例（``ctx.plugin(mount_unit(unit))``，热插拔 API 的首个真实
消费者）；``shutdown_cluster`` → ``fiber.dispose()``。多集群 = 多实例
（CoreUnit 不向宿主 provide 全局服务——supervisor 等每实例状态由实例
自持，多实例挂载天然隔离，无同名服务冲突）。

``CoreUnitHandle`` duck-type 现有 ``ClusterHandle`` 消费面
（spawn_agent/list_agents/terminate_agent/is_connected），命令经
``unit.handle_command`` 进程内直达 CoreUnit。manifest_ref 的解析/物化
由 CoreUnit 内部完成（对齐 Core 独立库 runner 范式，不经 wire DTO 往返）；
subject 仅注入 ManifestStore（``CoreUnitConfig.manifest_store``）。
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Awaitable, Callable
from dataclasses import replace
from functools import partial
from typing import TYPE_CHECKING, Any

from ghrah.protocol.enums import CommandType
from ghrah.protocol.types import (
    ListAgentsPayload,
    SendMessagePayload,
    SpawnAgentPayload,
    TerminateAgentPayload,
)

from ghrah.subject.errors import StableError
from ghrah.subject.project.paths import ProjectPaths
from ghrah.subject.runtime.ouroboros_bridge import mount_unit, wait_active
from ghrah.subject.unit.base import CommandContext

if TYPE_CHECKING:
    from ghrah.protocol.ports.execution import ConfinedShellRunner, WorkingDirectory
    from ouroboros import Context, Fiber  # type: ignore[import-untyped]

    from ghrah.subject.config import SubjectConfig

__all__ = [
    "CoreClusterRegistry",
    "CoreUnitHandle",
    "PROJECT_AGENT_MANAGE_INSTANCE_ID",
    "default_core_unit_factory",
]

# 与 Core startup._instance_id("ghrah.project_agent_manage") 对齐；
# 仅 Subject 装配层认识此包身份，不进 Core 源码。
PROJECT_AGENT_MANAGE_INSTANCE_ID = "ghrah-project_agent_manage"

_PROJECT_AGENT_MANAGE_HOST_COMMAND_GRANTS: dict[str, frozenset[str]] = {
    f"{PROJECT_AGENT_MANAGE_INSTANCE_ID}/add_project_agent": frozenset(
        {CommandType.PROJECT_ADD_AGENT.value}
    ),
    f"{PROJECT_AGENT_MANAGE_INSTANCE_ID}/remove_project_agent": frozenset(
        {CommandType.PROJECT_REMOVE_AGENT.value}
    ),
    f"{PROJECT_AGENT_MANAGE_INSTANCE_ID}/list_project_agents": frozenset(
        {CommandType.PROJECT_GET.value}
    ),
    f"{PROJECT_AGENT_MANAGE_INSTANCE_ID}/get_project_agent": frozenset(
        {CommandType.PROJECT_GET.value}
    ),
}

logger = logging.getLogger(__name__)

_INTERNAL_CMD_CTX = CommandContext.internal()


def _start_view(result: dict[str, Any]) -> Any:
    """把命令回执折成 ``AgentStartView``；失败抛 ``StableError``。"""
    from ghrah.protocol.views.core import AgentStartView

    if not result.get("success"):
        raise StableError("agent_start_failed", str(result.get("error") or "start rejected"))
    return AgentStartView.model_validate(result.get("data") or {})


class CoreUnitHandle:
    """单 cluster 的 Core 接入门面（ClusterHandle duck-type，进程内直达）。

    is_connected = 实例已挂载且未被 shutdown；关闭后命令返回 failure dict
    （对齐旧 transport 断连时的回执语义，消费者只看 ``success``）。
    """

    def __init__(
        self,
        registry: CoreClusterRegistry,
        cluster_id: str,
        project_id: str,
        project_root_locator: str,
        unit: Any,
    ) -> None:
        self._registry = registry
        self._cluster_id = cluster_id
        self._project_id = project_id
        self._project_root_locator = project_root_locator
        self._unit = unit
        self._alive = True

    @property
    def cluster_id(self) -> str:
        return self._cluster_id

    @property
    def project_id(self) -> str:
        return self._project_id

    @property
    def project_root_locator(self) -> str:
        return self._project_root_locator

    @property
    def is_connected(self) -> bool:
        """该 cluster 的 CoreUnit 实例是否仍在运行。"""
        return self._alive

    async def spawn_agent(self, payload: SpawnAgentPayload) -> dict[str, Any]:
        """经进程内 CoreUnit 发 spawn_agent（manifest_ref 由 CoreUnit 内部解析）。"""
        if not self._alive:
            return {"success": False, "error": f"cluster '{self._cluster_id}' is shut down"}
        if payload.project_id != self._project_id:
            return {"success": False, "error": "cluster_project_mismatch"}
        return await self._dispatch("spawn_agent", payload.model_dump(mode="json"))

    async def get_entity_runtime(self, agent_id: str) -> dict[str, Any]:
        """查询本集群中的实体运行状态，不懒启动。"""
        if not self._alive:
            return {
                "availability": "offline",
                "incarnation_id": None,
                "busy": None,
                "loaded_abilities": None,
            }
        return self._unit.get_entity_runtime(self._project_id, agent_id)

    async def entity_context(self, agent_id: str, operation: dict[str, Any]) -> dict[str, Any]:
        """将实体 Context 操作交给所属 Core。"""
        if not self._alive:
            raise ValueError("agent_offline")
        return await self._unit.entity_context(self._project_id, agent_id, operation)

    async def list_agents(self, project_id: str | None = None) -> list[dict[str, Any]]:
        """经进程内 CoreUnit 发 list_agents，返回 agent 信息列表。"""
        if not self._alive:
            return []
        requested_project = project_id or self._project_id
        if requested_project != self._project_id:
            return []
        result = await self._dispatch(
            "list_agents",
            ListAgentsPayload(project_id=requested_project).model_dump(mode="json"),
        )
        if not result.get("success"):
            return []
        data = result.get("data")
        if isinstance(data, list):
            return [a for a in data if isinstance(a, dict)]
        if isinstance(data, dict):
            agents = data.get("agents")
            if isinstance(agents, list):
                return [a for a in agents if isinstance(a, dict)]
        return []

    async def terminate_agent(self, agent_id: str, agent_name: str) -> dict[str, Any]:
        """经进程内 CoreUnit 发 terminate_agent，返回回执 dict。"""
        if not self._alive:
            return {"success": False, "error": f"cluster '{self._cluster_id}' is shut down"}
        payload = TerminateAgentPayload(
            project_id=self._project_id,
            agent_id=agent_id,
            name=agent_name,
        ).model_dump(mode="json")
        return await self._dispatch("terminate_agent", payload)

    async def create_assembly(self, spec: Any) -> Any:
        """按装配输入创建/恢复 Agent；失败抛错（调用方负责折成创建失败码）。"""
        result = await self._dispatch(
            "create_agent_assembly", {"spec": spec.model_dump(mode="json")}
        )
        return _start_view(result)

    async def start_assembly(self, agent_id: str) -> Any:
        """按实例快照启动 Agent（幂等；配置不来自模板）。"""
        if not self._alive:
            raise RuntimeError(f"cluster '{self._cluster_id}' is shut down")
        return _start_view(await self._dispatch("start_agent_assembly", {"agent_id": agent_id}))

    async def stop_assembly(self, agent_id: str) -> dict[str, Any]:
        """停止 Agent 进程并保留实例快照（幂等）。"""
        if not self._alive:
            return {"success": False, "error": f"cluster '{self._cluster_id}' is shut down"}
        return await self._dispatch("stop_agent_assembly", {"agent_id": agent_id})

    async def update_assembly(self, agent_id: str, spec: Any) -> dict[str, Any]:
        """用新的装配输入覆盖实例快照并应用。"""
        if not self._alive:
            return {"success": False, "error": f"cluster '{self._cluster_id}' is shut down"}
        return await self._dispatch(
            "update_agent_assembly",
            {"agent_id": agent_id, "spec": spec.model_dump(mode="json")},
        )

    async def update_model(
        self,
        agent_id: str,
        endpoint_name: str,
        model_overrides: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """只改实例快照里的模型段；在线实例重启生效。"""
        if not self._alive:
            return {"success": False, "error": f"cluster '{self._cluster_id}' is shut down"}
        return await self._dispatch(
            "update_agent_model",
            {
                "agent_id": agent_id,
                "endpoint_name": endpoint_name,
                "model_overrides": model_overrides,
            },
        )

    async def delete_assembly(self, agent_id: str) -> dict[str, Any]:
        """停止（若在线）并删除实例快照；两边都不存在时幂等成功。"""
        if not self._alive:
            return {"success": False, "error": f"cluster '{self._cluster_id}' is shut down"}
        return await self._dispatch("delete_agent_assembly", {"agent_id": agent_id})

    async def send_message(self, payload: SendMessagePayload) -> dict[str, Any]:
        """把消息定向发给本 cluster 的 CoreUnit，避免全局命令路由串群。"""
        if not self._alive:
            return {"success": False, "error": f"cluster '{self._cluster_id}' is shut down"}
        if payload.project_id != self._project_id:
            return {"success": False, "error": "cluster_project_mismatch"}
        return await self._dispatch("send_message", payload.model_dump(mode="json"))

    async def dispatch(self, command: str, payload: dict[str, Any]) -> dict[str, Any]:
        """向本 cluster CoreUnit 定向派发内部命令。"""
        if not self._alive:
            return {"success": False, "error": f"cluster '{self._cluster_id}' is shut down"}
        payload_project_id = str(payload.get("project_id") or "")
        if payload_project_id and payload_project_id != self._project_id:
            return {"success": False, "error": "cluster_project_mismatch"}
        return await self._dispatch(command, payload)

    async def shutdown(self) -> None:
        """关闭该 cluster（dispose CoreUnit fiber，幂等）。"""
        await self._registry.shutdown_cluster(self._cluster_id)

    async def _dispatch(self, command: str, payload: dict[str, Any]) -> dict[str, Any]:
        # Core 的载荷模型已不含 cluster 概念（且 extra="forbid"）；这里统一剥掉
        # Subject 内部仍在使用的 cluster_id，避免契约漂移传导到每一次命令。
        payload = {key: value for key, value in payload.items() if key != "cluster_id"}
        result = await self._unit.handle_command(command, payload, _INTERNAL_CMD_CTX)
        if not isinstance(result, dict):
            return {"success": False, "error": f"Unexpected result for {command}"}
        return result


class _ClusterEntry:
    """一个已挂载 cluster 的登记项。"""

    __slots__ = ("fiber", "handle", "project_id", "project_root_locator", "unit")

    def __init__(
        self,
        unit: Any,
        fiber: Fiber,
        handle: CoreUnitHandle,
        project_id: str,
        project_root_locator: str,
    ) -> None:
        self.unit = unit
        self.fiber = fiber
        self.handle = handle
        self.project_id = project_id
        self.project_root_locator = project_root_locator


class CoreClusterRegistry:
    """cluster → CoreUnit 实例注册表（ensure/get/shutdown，幂等）。

    ``unit_factory: (cluster_id, project_id, project_root_locator) -> unit``
    （duck-typed，默认 ``default_core_unit_factory``；测试注入假工厂）。
    """

    def __init__(
        self,
        *,
        unit_factory: Callable[[str, str, str], Any],
        ability_grant_policy: Any = None,
    ) -> None:
        self._unit_factory = unit_factory
        self._ctx: Context | None = None
        self._clusters: dict[str, _ClusterEntry] = {}
        # per-cluster 互斥：ensure/shutdown 的检查-挂载-登记窗口含多个 await
        # （wait_active 最长 10s），无锁时并发调用会双挂载 CoreUnit（双 fiber
        # 指向同一 project sqlite），必须串行化。
        self._locks: dict[str, asyncio.Lock] = {}
        # 能力关系库按项目共享（观测端管理面与 Core 执行面必须同一实例）；
        # 生命周期到 registry.stop()，cluster 重启不重开、不关闭。
        self._ability_grant_policy = ability_grant_policy
        self._ability_stores: dict[str, Any] = {}
        self._ability_store_lock = asyncio.Lock()

    def bind(self, ctx: Context) -> None:
        """绑定宿主 ctx（unit.init 时调用；运行时挂载经它 ctx.plugin）。"""
        self._ctx = ctx

    @property
    def cluster_ids(self) -> list[str]:
        return list(self._clusters)

    def _lock_for(self, cluster_id: str) -> asyncio.Lock:
        """取/建 per-cluster 锁（事件循环内同步完成，无竞态窗口）。"""
        lock = self._locks.get(cluster_id)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[cluster_id] = lock
        return lock

    async def ensure_cluster(
        self,
        cluster_id: str,
        *,
        project_id: str,
        project_root_locator: str,
    ) -> CoreUnitHandle:
        """幂等挂载/取某 cluster 的 CoreUnit 实例（per-cluster 互斥）。"""
        if not project_id:
            raise ValueError("project_id required")
        if not project_root_locator:
            raise ValueError("project_root_locator required")
        async with self._lock_for(cluster_id):
            entry = self._clusters.get(cluster_id)
            if entry is not None:
                if (
                    entry.project_id != project_id
                    or entry.project_root_locator != project_root_locator
                ):
                    raise StableError(
                        "cluster_owner_conflict",
                        f"{cluster_id} belongs to project {entry.project_id}",
                    )
                return entry.handle
            if self._ctx is None:
                raise ValueError(
                    "cluster_mount_failed: CoreClusterRegistry has not been bound to a Context."
                )

            fiber: Fiber | None = None
            try:
                unit = self._unit_factory(cluster_id, project_id, project_root_locator)
                prepare = getattr(self._unit_factory, "prepare", None)
                if callable(prepare):
                    await prepare(unit, cluster_id, project_id, project_root_locator)
                fiber = self._ctx.plugin(mount_unit(unit))
                await wait_active(fiber, timeout=10.0)
            except BaseException as exc:
                if fiber is not None:
                    # 半挂载回收：不留无主 fiber（泄漏 + 双写同一 project sqlite）。
                    with contextlib.suppress(Exception):
                        await fiber.dispose()
                release = getattr(self._unit_factory, "release", None)
                if callable(release):
                    await release(cluster_id)
                if isinstance(exc, asyncio.CancelledError):
                    raise
                raise ValueError(f"cluster_mount_failed: {cluster_id}: {exc}") from exc
            handle = CoreUnitHandle(self, cluster_id, project_id, project_root_locator, unit)
            self._clusters[cluster_id] = _ClusterEntry(
                unit, fiber, handle, project_id, project_root_locator
            )
            logger.info("CoreClusterRegistry: mounted cluster '%s'", cluster_id)
            return handle

    def locator_for(self, project_id: str) -> str | None:
        """按项目取已挂载单元的项目根定位符（供 Core 端口的库路径解析）。"""
        for entry in self._clusters.values():
            if entry.project_id == project_id:
                return entry.project_root_locator
        return None

    def get_handle(self, cluster_id: str) -> CoreUnitHandle:
        """取已挂载 handle；不存在 raise KeyError。"""
        entry = self._clusters.get(cluster_id)
        if entry is None:
            raise KeyError(cluster_id)
        return entry.handle

    def has_cluster(self, cluster_id: str) -> bool:
        return cluster_id in self._clusters

    def get_message_manager(self, project_id: str) -> Any:
        """取得项目共享的 Core 消息权威，禁止另开第二个管理器。"""
        for entry in self._clusters.values():
            if entry.project_id == project_id:
                manager = getattr(getattr(entry.unit, "_config", None), "message_manager", None)
                if manager is not None:
                    return manager
        raise KeyError(project_id)

    async def shutdown_cluster(self, cluster_id: str) -> None:
        """dispose 某 cluster 的 fiber（handle 失效，幂等；与 ensure 互斥）。"""
        async with self._lock_for(cluster_id):
            entry = self._clusters.pop(cluster_id, None)
            if entry is None:
                return
            entry.handle._alive = False
            try:
                await entry.fiber.dispose()
            finally:
                release = getattr(self._unit_factory, "release", None)
                if callable(release):
                    await release(cluster_id)
        logger.info("CoreClusterRegistry: disposed cluster '%s'", cluster_id)

    # ── 能力关系库服务面（观测端管理面与 Core 执行面共享）──

    async def ability_store(self, project_id: str, project_root_locator: str) -> Any:
        """按项目懒打开并复用能力关系库；关闭由 registry.stop() 统一负责。"""
        if not project_id:
            raise ValueError("project_id required")
        if not project_root_locator:
            raise ValueError("project_root_locator required")
        async with self._ability_store_lock:
            store = self._ability_stores.get(project_id)
            if store is not None:
                return store
            from ghrah.ability.access import AbilityAccessStore

            path = ProjectPaths.from_locator(project_root_locator).action_chain_db_path
            store = await AbilityAccessStore.open(
                path,
                project_id,
                operators=frozenset({"deployment"}),
                runs=lambda agent: self._current_run(project_id, agent),
            )
            self._ability_stores[project_id] = store
            return store

    def operator_identity(self, project_id: str) -> Any:
        """受信操作员身份：路径/配置注入，不从请求体读取。"""
        from ghrah.ability.access import AccessIdentity

        return AccessIdentity(project_id, "deployment", None, operator=True, source="admin")

    def _current_run(self, project_id: str, agent: str) -> str | None:
        for entry in self._clusters.values():
            if entry.project_id != project_id:
                continue
            supervisor = getattr(entry.unit, "supervisor", None) or getattr(
                entry.unit, "_supervisor", None
            )
            if supervisor is None:
                continue
            try:
                run = supervisor.incarnation_for_agent(agent)
            except Exception:
                continue
            if run:
                return str(run)
        return None

    async def agent_tool_snapshot(self, project_id: str, agent_id: str) -> tuple[str, ...] | None:
        """读取 Agent 当前可见工具名；跨 cluster 查找，取不到返回 None。"""
        for entry in self._clusters.values():
            if entry.project_id != project_id:
                continue
            method = getattr(entry.unit, "tool_snapshot", None)
            if not callable(method):
                continue
            try:
                snapshot = await method(agent_id)
            except Exception:
                continue
            if snapshot is not None:
                return tuple(snapshot)
        return None

    async def close_ability_stores(self) -> None:
        """关闭全部项目的能力关系库（unit stop 时调用，幂等）。"""
        async with self._ability_store_lock:
            stores = list(self._ability_stores.values())
            self._ability_stores.clear()
        for store in stores:
            await store.close()

    async def stop(self) -> None:
        """关闭全部 cluster 与项目能力关系库（unit.stop 时调用，幂等）。"""
        for cluster_id in list(self._clusters):
            await self.shutdown_cluster(cluster_id)
        await self.close_ability_stores()


def default_core_unit_factory(
    config: SubjectConfig,
    llm_factory: Callable[[Any], Any] | None = None,
    room_projector: Callable[[Any], Awaitable[None]] | None = None,
    ability_store_resolver: Callable[[str, str], Awaitable[Any]] | None = None,
    shell_cwd_lookup: Callable[[str], Awaitable[str | None]] | None = None,
    shell_allow_lookup: Callable[[str], Awaitable[list[dict[str, str]]]] | None = None,
    *,
    workspace_root: str | None = None,
    shell_runner_for: Callable[[str], ConfinedShellRunner] | None = None,
    working_directory_lookup: Callable[[str, str], Awaitable[WorkingDirectory]] | None = None,
) -> Callable[[str, str, str], Any]:
    """生产工厂：(cluster_id, project_id, root_locator) → CoreUnit。

    persistence_factory 注入 Project Root 内的 chain sqlite（经
    ProjectPaths 定位）——agent 链真相源永远落在目标 Project Root；
    空 locator 直接拒绝（不再回退实例级全局库）。

    ``manifest_store`` 注入 CoreUnitConfig.manifest_store，供 CoreUnit 内部
    解析 manifest_ref spawn（对齐 Core 独立库 runner 范式）。由
    ``CoreClusterRegistryUnit.init`` 从 ctx 取 ``MANIFEST_STORE`` 后传入
    （挂载顺序保证 store 先于 CoreUnit，见 mount_builtin_units）。

    ``llm_factory`` 为可选的 per-cluster LLM 工厂注入（透传
    CoreUnitConfig.llm_factory；None = Core 内建默认 agentconf 解析）。
    部署方显式声明 LLM 出口的程序化接缝——SubjectConfig 暂不暴露用户级
    字段（零隐式；测试/嵌入方经 CoreClusterRegistryUnit(unit_factory=...)
    或本参数注入）。
    """
    from ghrah.communication import MessageManager
    from ghrah.core.unit import (  # type: ignore[import-untyped]
        CoreUnitConfig,
        create_core_unit,
    )

    managers: dict[str, tuple[str, MessageManager, set[str]]] = {}
    memberships: dict[str, str] = {}
    owned_ability_stores: dict[str, Any] = {}
    manager_lock = asyncio.Lock()

    async def prepare(unit: Any, cluster_id: str, project_id: str, locator: str) -> None:
        async with manager_lock:
            existing = managers.get(project_id)
            if existing and existing[0] != locator:
                raise ValueError("Project message database owner conflict")
            path = ProjectPaths.from_locator(locator).action_chain_db_path
            if existing is None:
                paths = ProjectPaths.from_locator(locator)
                adopt_legacy_chain = paths.permits_legacy_chain_adoption(project_id)
                manager = MessageManager(
                    path,
                    project_id=project_id,
                    agent_ids=(),
                    session_routing=True,
                    allow_persisted_agents=True,
                    adopt_legacy_chain=adopt_legacy_chain,
                )
                await manager.open(prepare_context=True)
                if room_projector is not None:
                    manager.configure_room_projector(room_projector)
                existing = (locator, manager, set())
                managers[project_id] = existing
            existing[2].add(cluster_id)
            memberships[cluster_id] = project_id
            unit._config = replace(
                unit._config,
                message_manager=existing[1],
                persistence_factory=existing[1].context_backend,
            )
            # builtin 模式：授权关系库按项目共享（观测端管理面与 Core 执行面
            # 必须看到同一实例）；cluster 重启不重开、不关闭，统一由
            # registry.stop() 收口。
            if ability_store_resolver is not None:
                store = await ability_store_resolver(project_id, locator)
            else:
                # 兼容直接构造 default_core_unit_factory 的嵌入/测试路径：
                # 无 registry 服务时本地打开；生产挂载路径始终注入
                # resolver，保证与观测端管理面共享同一 store。
                from ghrah.ability.access import AbilityAccessStore

                def runs(agent: str) -> str | None:
                    supervisor = getattr(unit, "supervisor", None)
                    if supervisor is None:
                        return None
                    try:
                        return supervisor.incarnation_for_agent(agent)
                    except Exception:
                        return None

                store = await AbilityAccessStore.open(
                    path,
                    project_id,
                    operators=frozenset({"deployment"}),
                    runs=runs,
                )
                owned_ability_stores[cluster_id] = store
            unit._config = replace(
                unit._config,
                ability_store=store,
                ability_grant_policy=config.ability_grant_policy,
            )

    async def release(cluster_id: str) -> None:
        async with manager_lock:
            store = owned_ability_stores.pop(cluster_id, None)
            if store is not None:
                await store.close()
            project_id = memberships.pop(cluster_id, None)
            if project_id is None:
                return
            entry = managers[project_id]
            entry[2].discard(cluster_id)
            if not entry[2]:
                await entry[1].close()
                managers.pop(project_id)

    def factory(cluster_id: str, project_id: str, project_root_locator: str) -> Any:
        return create_core_unit(build_config(project_id, project_root_locator))

    def build_config(project_id: str, project_root_locator: str) -> Any:
        """按项目构造 CoreUnitConfig（供旧工厂与端口装配共用）。"""
        if not project_root_locator:
            raise ValueError("project_root_locator required")

        async def shell_cwd_provider() -> str | None:
            if shell_cwd_lookup is None:
                return None
            return await shell_cwd_lookup(project_id)

        core_config = CoreUnitConfig(
            project_id=project_id,
            hitl_timeout=config.hitl.wait_timeout,
            workspace_root=workspace_root if workspace_root is not None else config.workspace_root,
            # AgentConf 库路径与 REST 控制面同源：spawn 校验/默认 LLM 工厂读同一份库。
            # 仅在非空时传入：旧版 ghrah-core 没有该字段，未配置路径的部署不应因此起不来。
            **({"agentconf_db_path": config.agentconf_db_path} if config.agentconf_db_path else {}),
            auto_approve_abilities=tuple(config.hitl_policy.auto_approve_abilities),
            require_approval_by_default=config.hitl_policy.require_approval_by_default,
            safe_extra_commands=tuple(config.hitl_policy.safe_extra_commands),
            safe_extra_sub_commands=tuple(
                (base, tuple(subs))
                for base, subs in config.hitl_policy.safe_extra_sub_commands.items()
            ),
            hitl_consecutive_timeout_limit=config.hitl_policy.hitl_consecutive_timeout_limit,
            hitl_degraded_timeout=config.hitl_policy.hitl_degraded_timeout,
            environment_injection=config.hitl_policy.environment_injection,
            **({"command_runner": shell_runner_for(project_id)} if shell_runner_for else {}),
            # 实例配置快照：运行期配置权威落在项目 Root 内，与链库同目录。
            agent_instances_path=str(
                ProjectPaths.from_locator(project_root_locator).db_dir / "agents.sqlite3"
            ),
            shell_cwd_provider=shell_cwd_provider if shell_cwd_lookup is not None else None,
            working_directory_provider=partial(working_directory_lookup, project_id)
            if working_directory_lookup is not None
            else None,
            shell_allow_lookup=partial(shell_allow_lookup, project_id)
            if shell_allow_lookup is not None
            else None,
            # 能力来源装配模式：同一模式决定声明目录、工具实例与 Skill 读取服务。
            ability_install_root=config.ability.install_root,
            ability_filesystem_roots=config.ability.filesystem_roots,
            permission_authority=config.ability.permission_authority,
            mcp=config.mcp,
            llm_factory=llm_factory,
            host_command_grants=_PROJECT_AGENT_MANAGE_HOST_COMMAND_GRANTS,
            # 启动授权策略：把 manifest 声明的能力包转成授权事实。
            ability_grant_policy=config.ability_grant_policy,
            # Room 投影器：房间状态归 Subject，Core 只回调。
            room_projector=room_projector,
        )
        return core_config

    factory.prepare = prepare
    factory.release = release
    factory.build_config = build_config
    return factory
