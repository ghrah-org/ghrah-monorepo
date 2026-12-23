"""Agent 管理与生命周期动作的路由输入 DTO：只声明字段，不承载业务校验。"""

from dataclasses import dataclass

from ghrah.entity.common import DTO, PresenceDTO


@dataclass(frozen=True, slots=True)
class AgentCreateDTO(DTO):
    """创建受管 Agent 的输入。"""

    request_id: str
    name: str
    model_endpoint: str | None = None
    system_prompt: str = ""
    max_iterations: int = -1
    communication_timeout: float = 300.0
    model_options: dict | None = None
    abilities: list | None = None
    visible_abilities: list | None = None


@dataclass(frozen=True, slots=True)
class AgentCreationGetDTO(DTO):
    """仅按创建编号查询，主体由受信会话提供。"""

    request_id: str


@dataclass(frozen=True, slots=True)
class AgentGetDTO(DTO):
    """读取受管 Agent 的输入。"""

    agent_id: str


@dataclass(frozen=True, slots=True)
class AgentConfigureDTO(DTO):
    """修改 Agent 基础配置的输入。"""

    agent_id: str
    expected_revision: int
    model_endpoint: str | None
    system_prompt: str
    model_options: dict | None = None
    max_iterations: int | None = None
    communication_timeout: float | None = None


@dataclass(frozen=True, slots=True)
class AgentExecutionConfigureDTO(DTO):
    """修改 Agent 执行配置的输入。"""

    agent_id: str
    configured_slots: int | None
    expected_revision: int


@dataclass(frozen=True, slots=True)
class AgentBranchCreateDTO(DTO):
    """为 Agent 创建分支的输入。"""

    agent_id: str
    name: str
    request_id: str


@dataclass(frozen=True, slots=True)
class AgentBranchConfigurationDTO(DTO):
    """读取 Agent 分支配置的输入。"""

    agent_id: str
    branch_id: str


@dataclass(frozen=True, slots=True)
class AgentBranchConfigureDTO(DTO):
    """修改 Agent 分支配置的输入。"""

    agent_id: str
    branch_id: str
    expected_head: str
    configuration: dict
    request_id: str
    expected_revision: str | None = None


@dataclass(frozen=True, slots=True)
class AgentStartDTO(DTO):
    """启动受管 Agent 的输入。"""

    agent_id: str
    instance_id: str
    expected_revision: int


@dataclass(frozen=True, slots=True)
class AgentStopDTO(DTO):
    """停止受管 Agent 的输入。"""

    agent_id: str
    instance_id: str


@dataclass(frozen=True, slots=True)
class AgentRetireDTO(DTO):
    """退役受管 Agent 的输入。"""

    agent_id: str
    finish: bool


@dataclass(frozen=True, slots=True)
class AdmitDTO(PresenceDTO):
    """接纳 Agent 实例的输入；全部字段可选。"""

    service: str | None = None
    agent_id: str | None = None
    instance_id: str | None = None
    domain_id: str | None = None
    model_path: str | None = None
    config_revision: int | None = None


@dataclass(frozen=True, slots=True)
class WithdrawDTO(PresenceDTO):
    """撤回 Agent 实例的输入。"""

    domain_id: str
    service: str | None = None
    instance_id: str | None = None
    agent_id: str | None = None


@dataclass(frozen=True, slots=True)
class AgentCaller:
    """经宿主核定的普通 Agent 管理身份及受托权限。"""

    principal: str
    permissions: frozenset[str]
    domain_id: str | None
