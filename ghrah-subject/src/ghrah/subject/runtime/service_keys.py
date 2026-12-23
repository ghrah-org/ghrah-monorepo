# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""Typed service keys and runtime service contracts for Subject units.

聚合裁决（1787900000000）后收敛：Agent 运行期基建（Ability 执行/权限/
HITL/ActionChain 存储）单源归 Core；Subject 服务面 = 外围管理
（workspace/sandbox/task/project/manifest/recovery/observer/ledger 读侧/
cluster 调度）。历史 key（HITL_*/PERMISSION/PERSISTENCE/ABILITY_EXECUTOR/
CAPABILITY_REGISTRY/CLUSTER_TRANSPORT_MANAGER）随旧实现剔除。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Protocol

from ghrah.subject.sandbox.executor import SandboxExecutor
from ghrah.subject.sandbox.workspace import WorkspaceManager
from ghrah.subject.service_key import SubjectServiceKey
from ghrah.subject.task.store import TaskStore
from ghrah.subject.workspace.models import WorkspaceRecord

if TYPE_CHECKING:
    from ghrah.protocol.views.core import AgentAssemblySpec, AgentStartView

    from ghrah.subject.project.models import AgentRecord, ProjectRecord
    from ghrah.subject.room.models import RoomLogRecord

__all__ = [
    "ABILITY_ACCESS",
    "COMMAND_BRIDGE",
    "COMMAND_RUNNER",
    "CORE_CLUSTER_REGISTRY",
    "DESIRED_STATE_STORE",
    "EVENT_BRIDGE",
    "LEDGER",
    "MCP_CLIENT_REGISTRY",
    "OBSERVER_ENDPOINT",
    "OBSERVER_EVENT_BUS",
    "PROJECT_MANAGER",
    "PROJECT_STORE",
    "RECONCILIATION_SERVICE",
    "ROOM_MANAGER",
    "ROOM_STORE",
    "SANDBOX_EXECUTOR",
    "SESSION_REGISTRY",
    "TASK_MANAGER",
    "TASK_STORE",
    "TEMPLATE_STORE",
    "WORKSPACE_MANAGER",
    "WORKSPACE_SERVICE",
    "ClusterHandle",
    "CommandRunner",
    "CoreClusterRegistryService",
    "ObserverEventBus",
    "ProjectManagerService",
    "RoomManagerService",
    "SubjectServiceKey",
    "TaskManagerService",
    "WorkspaceService",
]


class AbilityAccessHandle(Protocol):
    """按项目取到的能力关系库句柄（store + 受信操作员身份）。"""

    @property
    def project_id(self) -> str:
        """项目标识。"""

    @property
    def store(self) -> Any:
        """``AbilityAccessStore`` 实例（唯一写入口，调用方不得再开第二个连接）。"""

    @property
    def operator(self) -> Any:
        """受信操作员 ``AccessIdentity``（source=admin）。"""


class AbilityAccessService(Protocol):
    """能力关系库的服务面：按项目懒打开/复用/关闭，操作员身份由服务端注入。"""

    async def acquire(self, project_id: str, project_root_locator: str) -> AbilityAccessHandle:
        """取项目的能力访问句柄；项目/能力来源不可用时抛明确错误。"""

    async def agent_tool_snapshot(self, project_id: str, agent_id: str) -> tuple[str, ...] | None:
        """读取 Agent 当前可见工具名；不在运行返回 None。"""

    async def close(self) -> None:
        """关闭全部项目的 store（unit stop 时调用）。"""


class WorkspaceService(Protocol):
    """Workspace contract required by runtime units."""

    @property
    def root_path(self) -> str:
        """Return the workspace root path."""

    async def create_workspace(self, agent_name: str) -> Any:
        """Create or return a workspace for an agent."""

    def resolve_agent_path(self, agent_name: str) -> str | None:
        """Resolve an agent name to its workspace path, if present."""

    def resolve_agent_default_path(self, agent_name: str) -> str | None:
        """Resolve an agent name to its default workspace path."""

    def get_workspace_record(self, workspace_id: str) -> WorkspaceRecord | None:
        """Return the WorkspaceRecord for a workspace_id, if registered."""


class CommandRunner(Protocol):
    """Command execution contract used by sandbox-facing units."""

    async def run_command(
        self,
        command: str,
        *,
        cwd: str | None = None,
        timeout: float | None = None,
    ) -> Any:
        """Run a command and return an implementation-defined result."""


class TaskManagerService(Protocol):
    """Task command orchestration contract exposed to runtime dispatch."""

    async def handle_command(self, command: str, payload: dict[str, Any]) -> dict[str, Any]:
        """Dispatch a task command. Returns a dispatcher-shape result dict."""


class ProjectManagerService(Protocol):
    """Project command orchestration contract exposed to runtime dispatch."""

    async def handle_command(self, command: str, payload: dict[str, Any]) -> dict[str, Any]:
        """Dispatch a project command. Returns a dispatcher-shape result dict."""

    async def bootstrap_default_project(self) -> ProjectRecord:
        """建 default project 并 ProjectStore.upsert，返回记录。"""

    async def adopt_existing_agents(self, project_id: str, cluster_id: str) -> list[AgentRecord]:
        """经 registry.list_agents 取现有 agent，补登记为 AgentRecord 并加入
        project.agents，返回列表。"""

    async def mark_agent_runtime(
        self,
        project_id: str,
        agent_id: str,
        runtime_error: str | None,
        *,
        status: str | None = None,
    ) -> None:
        """持久化实例运行诊断（running / stopped / failed；best-effort，允许陈旧）。"""

    async def restore_agent_if_desired(
        self, project_id: str, agent_id: str, agent_name: str
    ) -> tuple[str | None, str | None]:
        """锁内重读持久意图并恢复实例，避免启动显式停止的实体。"""

    def mark_recovery_pending(self, project_id: str, agent_keys: list[str]) -> None:
        """登记该项目等待恢复的 Agent（进程内恢复进度）。"""

    def clear_recovery_pending(self, project_id: str, agent_key: str | None = None) -> None:
        """清除一个或整个项目的恢复中标记。"""

    def is_recovery_pending(self, project_id: str, agent_key: str) -> bool:
        """该 Agent 是否正在等待或执行恢复。"""

    async def wait_for_recovery(self, project_id: str, agent_key: str) -> None:
        """等待指定 Agent 本轮恢复结束，不保证恢复成功。"""


class RoomManagerService(Protocol):
    """Room command orchestration contract exposed to runtime dispatch.

    send 收敛点（双调用方分流）：Core send ability 经
    ``ctx.serial("command/room_send", ...)``（handle_command）或本服务直调
    ``append_log`` 落账，两路径同语义。
    """

    async def handle_command(self, command: str, payload: dict[str, Any]) -> dict[str, Any]:
        """Dispatch a room command. Returns a dispatcher-shape result dict."""

    async def get_log_page(
        self, room_id: str, *, since_seq: int, limit: int
    ) -> list[RoomLogRecord]:
        """按序从消息权威读通正文，供持久消费者（物料数据同步）处理。"""

    async def append_log(
        self,
        room_id: str,
        *,
        author: str,
        author_type: Any,
        data: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """分配 seq → 落库 → 广播 ROOM_LOG_APPENDED。"""

    async def resolve_recipients(
        self, room_ids: list[str], extra_targets: list[str] | None = None
    ) -> dict[str, Any]:
        """recipients = Σ room agent 成员 ∪ extra_targets 去重（send ability 用）。"""


class ClusterHandle(Protocol):
    """单 cluster 的 Core 接入门面契约（spawn/terminate/list_agents）。"""

    @property
    def is_connected(self) -> bool:
        """该 cluster 的 CoreUnit 实例是否在运行。"""

    @property
    def project_id(self) -> str:
        """返回 cluster 所属项目。"""

    async def get_entity_runtime(self, agent_id: str) -> dict[str, Any]:
        """查询稳定身份当前对应的执行实例。"""

    async def entity_context(self, agent_id: str, operation: dict[str, Any]) -> dict[str, Any]:
        """访问在线实体的受限上下文端口。"""

    async def spawn_agent(self, payload: Any) -> dict[str, Any]:
        """发 spawn_agent，返回 command_result dict。"""

    async def list_agents(self, project_id: str | None = None) -> list[dict[str, Any]]:
        """发 list_agents，返回 agent 信息列表。"""

    async def terminate_agent(self, agent_id: str, agent_name: str) -> dict[str, Any]:
        """发 terminate_agent，返回 command_result dict。"""

    async def create_assembly(self, spec: AgentAssemblySpec) -> AgentStartView:
        """将装配规格提交给 Core，返回可用实例的回执。"""

    async def start_assembly(self, agent_id: str) -> Any:
        """按实例快照启动 Agent（幂等）。"""

    async def stop_assembly(self, agent_id: str) -> dict[str, Any]:
        """停止 Agent 进程并保留快照。"""

    async def update_assembly(self, agent_id: str, spec: Any) -> dict[str, Any]:
        """用新的装配输入覆盖实例快照并应用。"""

    async def delete_assembly(self, agent_id: str) -> dict[str, Any]:
        """停止（若在线）并删除实例快照。"""

    async def update_model(
        self,
        agent_id: str,
        endpoint_name: str,
        model_overrides: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """只改实例快照里的模型段。"""

    async def send_message(self, payload: Any) -> dict[str, Any]:
        """向本 cluster 内指定 agent 发消息。"""


class CoreClusterRegistryService(Protocol):
    """cluster = CoreUnit 实例注册表契约（进程内运行时挂载/卸载）。"""

    async def ensure_cluster(
        self,
        cluster_id: str,
        *,
        project_id: str,
        project_root_locator: str,
    ) -> ClusterHandle:
        """幂等挂载/取某 cluster 的 CoreUnit 实例 handle。"""

    def get_handle(self, cluster_id: str) -> ClusterHandle:
        """取已挂载 handle；不存在 raise KeyError。"""

    def get_message_manager(self, project_id: str) -> Any:
        """读取已装配的项目 MessageManager，不隐式启动。"""

    def has_cluster(self, cluster_id: str) -> bool:
        """某 cluster 实例是否已挂载。"""

    async def shutdown_cluster(self, cluster_id: str) -> None:
        """dispose 某 cluster 的 fiber（handle 失效）。"""

    async def stop(self) -> None:
        """dispose 全部 cluster（unit.stop 时调用）。"""


class ObserverEventBus(Protocol):
    """Observer-facing event bridge contract."""

    async def publish(self, event_type: str, payload: dict[str, Any]) -> int:
        """Publish an event to observer sessions."""

    def subscribe(self, *args: Any, **kwargs: Any) -> Any:
        """Subscribe an observer session."""


class _ReservedService(Protocol):
    """Placeholder protocol for services planned for future stages."""


WORKSPACE_SERVICE = SubjectServiceKey[WorkspaceService]("workspace_service")
WORKSPACE_MANAGER = SubjectServiceKey[WorkspaceManager]("workspace_manager", WorkspaceManager)
COMMAND_RUNNER = SubjectServiceKey[CommandRunner]("command_runner")
LEDGER = SubjectServiceKey[Any]("ledger")
SANDBOX_EXECUTOR = SubjectServiceKey[SandboxExecutor]("sandbox_executor", SandboxExecutor)
# 实例级 Agent 模板库：创建服务的唯一模板来源（T1-a 的 TemplateStore）。
TEMPLATE_STORE = SubjectServiceKey[Any]("agent_template_store")
OBSERVER_ENDPOINT = SubjectServiceKey[Any]("observer_endpoint")
OBSERVER_EVENT_BUS = SubjectServiceKey[ObserverEventBus]("observer_event_bus")
TASK_MANAGER = SubjectServiceKey[TaskManagerService]("task_manager")
TASK_STORE = SubjectServiceKey[TaskStore]("task_store", TaskStore)
# 任务归因内核（S3）：facade 与 checker 注册表两个服务键（不改 legacy TASK_STORE 语义）
TASKSTORE_SERVICE = SubjectServiceKey[Any]("taskstore_service")
TASKSTORE_CHECKERS = SubjectServiceKey[Any]("taskstore_checkers")
CORE_CLUSTER_REGISTRY = SubjectServiceKey[CoreClusterRegistryService]("core_cluster_registry")
# Core 作用域端口注册表的注入键：名字就是协议包的 ``core.port``。
CORE_PORT_SERVICE = SubjectServiceKey[Any]("core.port")
# Core 全局目录端口的注入键（无作用域）。
CORE_CATALOG_SERVICE = SubjectServiceKey[Any]("core.catalog")
ABILITY_ACCESS = SubjectServiceKey[AbilityAccessService]("ability_access")
PROJECT_MANAGER = SubjectServiceKey[ProjectManagerService]("project_manager")
PROJECT_STORE = SubjectServiceKey["ProjectStore"]("project_store")
ROOM_MANAGER = SubjectServiceKey[RoomManagerService]("room_manager")
ROOM_STORE = SubjectServiceKey["RoomStore"]("room_store")


# Reserved for future integrations. The keys are intentionally real so
# dependency declarations can be written before the concrete services exist.
MCP_CLIENT_REGISTRY = SubjectServiceKey[_ReservedService]("mcp_client_registry")
SESSION_REGISTRY = SubjectServiceKey[_ReservedService]("session_registry")
COMMAND_BRIDGE = SubjectServiceKey[Any]("command_bridge")
EVENT_BRIDGE = SubjectServiceKey[Any]("event_bridge")


# recovery 服务键置于文件末尾：DesiredStateStore / ReconciliationService 为
# 具体类，置于末尾导入避免循环（recovery 模块本身不 import 本模块，
# 经 unit 注入依赖）。
from ghrah.subject.recovery.desired_state import (  # noqa: E402
    DesiredStateStore,
)
from ghrah.subject.recovery.reconciler import (  # noqa: E402
    ReconciliationService,
)

DESIRED_STATE_STORE = SubjectServiceKey[DesiredStateStore](
    "desired_state_store",
    DesiredStateStore,
)
RECOVERY_START = SubjectServiceKey[Any]("recovery_start")
RECONCILIATION_SERVICE = SubjectServiceKey[ReconciliationService](
    "reconciliation_service",
    ReconciliationService,
)
