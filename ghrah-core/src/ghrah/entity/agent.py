"""Agent 管理与生命周期动作的路由输入 DTO：只声明字段，不承载业务校验。"""

from dataclasses import dataclass

from ghrah.entity.common import InputDTO


@dataclass(frozen=True, slots=True)
class AgentCreateInputDTO(InputDTO):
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
class AgentGetInputDTO(InputDTO):
    """读取受管 Agent 的输入。"""

    agent_id: str


@dataclass(frozen=True, slots=True)
class AgentConfigureInputDTO(InputDTO):
    """修改 Agent 基础配置的输入。"""

    agent_id: str
    expected_revision: int
    model_endpoint: str | None
    system_prompt: str
    model_options: dict | None = None
    max_iterations: int | None = None
    communication_timeout: float | None = None


@dataclass(frozen=True, slots=True)
class AgentExecutionConfigureInputDTO(InputDTO):
    """修改 Agent 执行配置的输入。"""

    agent_id: str
    configured_slots: int | None
    expected_revision: int


@dataclass(frozen=True, slots=True)
class AgentBranchCreateInputDTO(InputDTO):
    """为 Agent 创建分支的输入。"""

    agent_id: str
    name: str
    request_id: str


@dataclass(frozen=True, slots=True)
class AgentBranchConfigurationInputDTO(InputDTO):
    """读取 Agent 分支配置的输入。"""

    agent_id: str
    branch_id: str


@dataclass(frozen=True, slots=True)
class AgentBranchConfigureInputDTO(InputDTO):
    """修改 Agent 分支配置的输入。"""

    agent_id: str
    branch_id: str
    expected_head: str
    configuration: dict
    request_id: str


@dataclass(frozen=True, slots=True)
class AgentStartInputDTO(InputDTO):
    """启动受管 Agent 的输入。"""

    agent_id: str
    instance_id: str
    expected_revision: int


@dataclass(frozen=True, slots=True)
class AgentStopInputDTO(InputDTO):
    """停止受管 Agent 的输入。"""

    agent_id: str
    instance_id: str


@dataclass(frozen=True, slots=True)
class AgentRetireInputDTO(InputDTO):
    """退役受管 Agent 的输入。"""

    agent_id: str
    finish: bool


@dataclass(frozen=True, slots=True)
class AdmitInputDTO(InputDTO):
    """接纳 Agent 实例的输入；全部字段可选。"""

    agent_id: str | None = None
    instance_id: str | None = None
    domain_id: str | None = None
    model_path: str | None = None
    config_revision: int | None = None


@dataclass(frozen=True, slots=True)
class WithdrawInputDTO(InputDTO):
    """撤回 Agent 实例的输入。"""

    domain_id: str
    instance_id: str | None = None
    agent_id: str | None = None


@dataclass(frozen=True, slots=True)
class AgentAbilityUpdateMembersInputDTO(InputDTO):
    """更新 Agent 实例成员池的输入。"""

    agent_id: str
    members: list
