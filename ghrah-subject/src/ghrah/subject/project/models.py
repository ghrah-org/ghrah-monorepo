# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""Project 隔离原语数据模型。

对齐 ``ghrah.protocol.types`` 的 ``ProjectInfoPayload`` schema：
``ProjectStatus`` / ``RecoveryAction`` 直接复用 protocol 枚举（单一真相源），
避免双定义漂移。``ProjectRecord`` 内部用 ``datetime``，序列化为 ISO str 以
匹配 wire payload；扩展 ``version``（乐观锁）、``archived_at``，并仅兼容
读取旧 ``deleted_at``。
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Literal
from uuid import uuid4

from ghrah.plugin.assembly import PluginAssembly
from ghrah.protocol.types import ProjectStatus, RecoveryAction
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    field_serializer,
    field_validator,
    model_validator,
)

__all__ = [
    "PROJECT_TRANSITIONS",
    "AGENT_TRANSITIONS_NOTE",
    "AgentDeletionState",
    "AgentOrigin",
    "AgentPresentation",
    "AgentRecord",
    "IsolationSpec",
    "PathGrant",
    "ProjectRecord",
    "ProjectRuntimeConfig",
    "ProjectStatus",
    "RecoveryAction",
    "RecoverySpec",
    "ShellAllowEntry",
    "WorkspaceMount",
    "WritableWorkspaceSpec",
    "can_transition",
    "make_project_record",
    "normalize_status",
]


class RecoverySpec(BaseModel):
    """Project 恢复策略。

    Attributes:
        on_restart: Subject 重启后该 project 的恢复动作。默认 resume（重建
            cluster + agent desired-state）。pause=暂停待人工；drop=丢弃。
    """

    model_config = ConfigDict(frozen=True)

    on_restart: RecoveryAction = RecoveryAction.RESUME


class PathGrant(BaseModel):
    """Agent 对某 workspace 子路径的访问授权。

    Attributes:
        workspace_id: 授权目标 workspace（须在 project.workspaces 内）。
        subpath: workspace 内子路径；``"."`` 表示整个 workspace 根。
    """

    model_config = ConfigDict(frozen=True)

    workspace_id: str
    subpath: str = "."


class WorkspaceMount(BaseModel):
    """Project 挂载的 workspace。

    Attributes:
        workspace_id: 被挂载的 workspace 主键。
        role: 自由文本角色（如 "default"/"scratch"），不预设语义。
        default_for_agents: 是否为 agent 所属 workspace 隐式落点
            （决策 B：MVP 强制全 project 至多一个 ``True``）。
    """

    model_config = ConfigDict(frozen=True)

    workspace_id: str
    role: str | None = None
    default_for_agents: bool = False

    @staticmethod
    def validate_single_default(mounts: list[WorkspaceMount]) -> WorkspaceMount | None:
        """校验 ``default_for_agents=True`` 唯一性（决策 B）。

        Returns:
            唯一的 default mount（若有），否则 None。

        Raises:
            ValueError: 多于一个 default mount。
        """
        defaults = [m for m in mounts if m.default_for_agents]
        if len(defaults) > 1:
            raise ValueError(
                "At most one WorkspaceMount may have default_for_agents=True "
                f"(found {len(defaults)})"
            )
        return defaults[0] if defaults else None


class WritableWorkspaceSpec(BaseModel):
    """创建 Project 时使用的可读写 Workspace 输入。"""

    model_config = ConfigDict(frozen=True)

    locator: str
    name: str = ""
    role: str | None = None
    default_for_agents: bool = False


class AgentPresentation(BaseModel):
    """创建时从模板快照的展示字段；之后只影响观察端，不影响 Core。"""

    model_config = ConfigDict(frozen=True)

    title: str = ""
    description: str = ""
    tags: list[str] = Field(default_factory=list)
    icon: str = ""
    deprecated: bool = False


class AgentOrigin(BaseModel):
    """来源审计：只记录「来自哪个模板的哪一版」。

    运行期不回读模板——模板只做创建时一次性填充，改模板不影响既有实例。
    """

    model_config = ConfigDict(frozen=True)

    template_id: str
    revision: int = Field(ge=1)


class AgentRecord(BaseModel):
    """项目记录里的 Agent 元素（薄对象）。

    只承载身份、展示、编排状态与来源，**不承载任何配置**：
    ``model``/``prompt``/``context``/``ability``/``permission``/``paths`` 的权威在
    Core 的实例快照，模板只在创建时填一次。

    旧形状（``AgentSpec``）的元素不兼容：含旧字段的行会因 ``extra="forbid"``
    直接解析失败，必须先跑 ``scripts/purge_legacy_agents.py`` 清空并留档。
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    agent_id: str = ""
    project_id: str = ""
    name: str
    presentation: AgentPresentation = Field(default_factory=AgentPresentation)
    origin: AgentOrigin | None = None
    desired_state: Literal["running", "stopped"] = "running"
    runtime_status: Literal["pending", "running", "stopped", "failed", "lost"] = "pending"
    last_error: str = ""
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    updated_at: datetime = Field(default_factory=lambda: datetime.now(UTC))

    @field_serializer("created_at", "updated_at")
    def _ser_dt(self, value: datetime) -> str:
        return value.isoformat()

    @field_validator("created_at", "updated_at", mode="before")
    @classmethod
    def _coerce_dt(cls, value: Any) -> Any:
        if value is None or isinstance(value, datetime):
            return value
        if isinstance(value, str):
            return datetime.fromisoformat(value)
        return value


class AgentDeletionState(BaseModel):
    """一次 Agent 硬删除的可重试进度（Subject 内部状态，不进 wire）。

    Core 侧的删除标记一旦写入即不可撤销；项目记录必须保留到 Core 清理成功，
    并在之后的本地步骤里继续可重试。``stage`` 表示最近一个已确认的阶段：

    - ``core_cleanup``：Core 清理尚未确认成功（记录仍像 Agent，但已标记失败）；
    - ``local_cleanup``：Core 已清理，Agent 已从项目记录移除，待清 Room 与引用；
    - ``completed``：整个删除流程结束，保留作重复删除的墓碑。

    ``template_decremented`` 在真正递减前先落库（意图标记），使崩溃后的重试
    只会少计一次，不会重复递减。
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    agent_id: str = ""
    name: str
    stage: Literal["core_cleanup", "local_cleanup", "completed"] = "core_cleanup"
    error: str = ""
    origin_template_id: str = ""
    origin_revision: int = 0
    template_decremented: bool = False
    started_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    updated_at: datetime = Field(default_factory=lambda: datetime.now(UTC))

    @field_serializer("started_at", "updated_at")
    def _ser_dt(self, value: datetime) -> str:
        return value.isoformat()

    @field_validator("started_at", "updated_at", mode="before")
    @classmethod
    def _coerce_dt(cls, value: Any) -> Any:
        if value is None or isinstance(value, datetime):
            return value
        if isinstance(value, str):
            return datetime.fromisoformat(value)
        return value


class IsolationSpec(BaseModel):
    """Project 隔离配置（Foxtrail Stage 3b 施加依据，MVP 仅记录）。
    agent_path_grants: agent_name → 其 PathGrant 列表（runtime 写操作前
        校验目标路径落在该 agent grants 内）。
    agent_private_dir: 是否为每个 agent 在 default workspace 内分配
        ``<workspace_root>/<agent_name>/`` 私有目录。
    effect_allowlist: 允许的 effect action 类名集合（收紧自全局）。
        MVP 用 ``set[str]`` 占位；Foxtrail Stage 3b 收紧为
        ``frozenset[ActionClass]``。None 表示不收紧（继承全局）。
    hitl_override: project 级 HITL 策略覆盖键值。
    task_scope: 是否将 agent 执行限定在 project 关联 task 作用域。
    """

    model_config = ConfigDict(frozen=True)

    agent_path_grants: dict[str, list[PathGrant]] = Field(default_factory=dict)
    agent_private_dir: bool = True
    effect_allowlist: set[str] | None = None
    hitl_override: dict[str, Any] | None = None
    task_scope: bool = True


PROJECT_TRANSITIONS: dict[ProjectStatus, frozenset[ProjectStatus]] = {
    ProjectStatus.ACTIVE: frozenset(
        {ProjectStatus.PAUSED, ProjectStatus.STOPPED, ProjectStatus.FAILED}
    ),
    ProjectStatus.PAUSED: frozenset({ProjectStatus.ACTIVE, ProjectStatus.STOPPED}),
    ProjectStatus.STOPPED: frozenset({ProjectStatus.ACTIVE}),
    ProjectStatus.FAILED: frozenset({ProjectStatus.ACTIVE, ProjectStatus.STOPPED}),
}

# 文档性常量：用于在注释/校验信息中引用状态机不变量，非运行期消费。
AGENT_TRANSITIONS_NOTE = (
    "ACTIVE<->PAUSED, ACTIVE/PAUSED->STOPPED, ACTIVE->FAILED, STOPPED/FAILED->ACTIVE"
)


def can_transition(current: ProjectStatus, target: ProjectStatus) -> bool:
    """current → target 是否为合法状态流转。"""
    return target in PROJECT_TRANSITIONS.get(current, frozenset())


def normalize_status(value: str | ProjectStatus) -> ProjectStatus:
    """str | ProjectStatus → ProjectStatus。"""
    if isinstance(value, ProjectStatus):
        return value
    return ProjectStatus(value)


class ProjectRuntimeConfig(BaseModel):
    """Project 运行期配置（内部装配语义，不进 wire）。

    与 ``ghrah.subject.config.ProjectConfig``（Unit 配置切片 dataclass）
    分属两层：此处是 ProjectRecord 持久化的 per-project 配置权威，
    ``plugins`` 是插件装配清单。
    """

    model_config = ConfigDict(frozen=True)

    plugins: PluginAssembly = Field(default_factory=PluginAssembly)


class ShellAllowEntry(BaseModel):
    """单个项目显式保存的 Shell 放行记忆。"""

    model_config = ConfigDict(frozen=True)

    kind: Literal["exact", "class"]
    key: str
    label: str
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))


class ProjectRecord(BaseModel):
    """Subject 内部 project 记录（对齐 protocol ``ProjectInfoPayload``）。

    独立定义（不继承 ``ProjectInfoPayload``）以使用 subject 侧
    ``WorkspaceMount``/``AgentSpec`` 强类型与 ``IsolationSpec`` 扩展字段；
    ``to_wire()`` 输出 ``ProjectInfoPayload`` 形态 dict 保证 wire 一一对应：
    - ``project_root_locator`` 是 Subject 独占内部状态 Root，不属于 workspaces；
    - 时间戳内部用 ``datetime(UTC)``，序列化为 ISO str。
    - ``recovery`` 内部用 ``RecoverySpec``，序列化为 ``RecoveryAction.value``。
    - ``archived_at`` 是资源可用性轴；``deleted_at`` 仅保留旧数据兼容读取。
    - ``config`` 是内部装配语义（plugins 装配清单），``to_wire()`` 不输出。
    - ``shell_allow`` 保存项目 Shell 记忆，由专用接口访问，``to_wire()`` 不输出。
    - ``deletions`` 保存可重试的 Agent 硬删除进度，``to_wire()`` 不输出。
    """

    model_config = ConfigDict(from_attributes=True)

    @model_validator(mode="before")
    @classmethod
    def _drop_retired_cluster_fields(cls, data: Any) -> Any:
        """读取旧记录时剥离已退役的集群字段（集群概念已删除）。

        旧库里 ``cluster_ids`` 是顶层列、``cluster_id`` 在每个 agent 上；两者
        都不再是模型字段。这里只做读侧归一化，不回写、不产生第二权威。
        """
        if not isinstance(data, dict):
            return data
        cleaned = {k: v for k, v in data.items() if k != "cluster_ids"}
        agents = cleaned.get("agents")
        if isinstance(agents, list):
            cleaned["agents"] = [
                {k: v for k, v in agent.items() if k != "cluster_id"}
                if isinstance(agent, dict)
                else agent
                for agent in agents
            ]
        return cleaned

    project_id: str
    name: str
    description: str = ""
    project_root_locator: str = ""
    # 空字符串表示 execute_command 不覆盖进程 cwd。
    shell_cwd: str = ""
    shell_allow: list[ShellAllowEntry] = Field(default_factory=list)
    manifest_ref: str = ""
    workspaces: list[WorkspaceMount] = Field(default_factory=list)
    agents: list[AgentRecord] = Field(default_factory=list)
    task_ids: list[str] = Field(default_factory=list)
    isolation: IsolationSpec = Field(default_factory=IsolationSpec)
    status: ProjectStatus = ProjectStatus.ACTIVE
    recovery: RecoverySpec = Field(default_factory=RecoverySpec)
    config: ProjectRuntimeConfig | None = None
    deletions: list[AgentDeletionState] = Field(default_factory=list)

    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    updated_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    version: int = 1
    archived_at: datetime | None = None
    deleted_at: datetime | None = None

    @field_serializer("created_at", "updated_at", "archived_at", "deleted_at")
    def _ser_dt(self, value: datetime | None) -> str | None:
        return value.isoformat() if value is not None else None

    @field_validator("created_at", "updated_at", "archived_at", "deleted_at", mode="before")
    @classmethod
    def _coerce_dt(cls, value: Any) -> Any:
        if value is None or isinstance(value, datetime):
            return value
        if isinstance(value, str):
            return datetime.fromisoformat(value)
        return value

    @field_serializer("recovery")
    def _ser_recovery(self, value: RecoverySpec) -> str:
        return value.on_restart.value

    @field_validator("recovery", mode="before")
    @classmethod
    def _coerce_recovery(cls, value: Any) -> Any:
        if isinstance(value, RecoverySpec):
            return value
        if isinstance(value, str):
            return RecoverySpec(on_restart=RecoveryAction(value))
        if isinstance(value, dict):
            return RecoverySpec.model_validate(value)
        return value

    def find_deletion(self, *, agent_id: str = "", name: str = "") -> AgentDeletionState | None:
        """按稳定 ID 或显示名查删除进度；两者都给时以 ID 优先。"""
        for item in self.deletions:
            if agent_id and item.agent_id == agent_id:
                return item
        if not agent_id:
            for item in self.deletions:
                if name and item.name == name:
                    return item
        return None

    def to_wire(self) -> dict[str, Any]:
        """输出 ``ProjectInfoPayload`` 形态 dict。

        recovery 为 ``RecoveryAction.value`` 字符串，时间戳 ISO str，含
        version/archived_at/deleted_at/workspaces/agents/task_ids。
        ``isolation`` 已纳入 ``ProjectInfoPayload``，Observer 可对运行时实际返回的
        隔离配置进行强类型读取。``config``、``shell_allow`` 与 ``deletions`` 不
        进此 wire。
        """
        return self.model_dump(mode="json", exclude={"config", "shell_allow", "deletions"})


def make_project_record(
    *,
    name: str,
    description: str = "",
    project_root_locator: str = "",
    manifest_ref: str = "",
    recovery: RecoverySpec | None = None,
) -> ProjectRecord:
    """创建新 project 记录：生成 project_id（uuid4 hex）、status=ACTIVE、
    created_at=updated_at=now(UTC)、空 workspaces/agents/task_ids。"""
    now = datetime.now(UTC)
    return ProjectRecord(
        project_id=uuid4().hex,
        name=name,
        description=description,
        project_root_locator=project_root_locator,
        manifest_ref=manifest_ref,
        status=ProjectStatus.ACTIVE,
        recovery=recovery if recovery is not None else RecoverySpec(),
        created_at=now,
        updated_at=now,
    )
