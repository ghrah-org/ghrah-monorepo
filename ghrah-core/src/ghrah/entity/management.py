"""能力授权、历史、轮次控制与人工输入动作的输入契约。"""

from dataclasses import dataclass

from ghrah.entity.common import DTO


@dataclass(frozen=True, slots=True)
class AbilityBindDTO(DTO):
    """绑定工具名。"""

    agent_id: str
    ref: dict
    name: str


@dataclass(frozen=True, slots=True)
class AbilityBindingsDTO(DTO):
    """读取默认绑定。"""

    agent_id: str


@dataclass(frozen=True, slots=True)
class AbilityBindingsReplaceDTO(DTO):
    """替换默认绑定。"""

    agent_id: str
    expected_version: str
    bindings: list


@dataclass(frozen=True, slots=True)
class AbilityGrantDTO(DTO):
    """授予能力。"""

    agent_id: str
    ref: dict


@dataclass(frozen=True, slots=True)
class AbilityHostConfigureDTO(DTO):
    """配置受托宿主。"""

    principal: str
    contract: str
    enabled: bool
    effects_for: dict | None


@dataclass(frozen=True, slots=True)
class AbilityInspectDTO(DTO):
    """检查能力授权。"""

    agent_id: str
    ref: dict


@dataclass(frozen=True, slots=True)
class AbilityMembersUpdateDTO(DTO):
    """更新实例成员。"""

    agent_id: str
    members: list


@dataclass(frozen=True, slots=True)
class AbilityRevokeDTO(DTO):
    """撤销能力。"""

    agent_id: str
    ref: dict


@dataclass(frozen=True, slots=True)
class AbilityUnbindDTO(DTO):
    """解除工具名绑定。"""

    agent_id: str
    name: str


@dataclass(frozen=True, slots=True)
class AgentHistoryEventsDTO(DTO):
    """查询历史事件。"""

    agent_id: str
    after: int = 0
    limit: int = 50
    through: int | None = None
    offset: int = 0


@dataclass(frozen=True, slots=True)
class AgentHistoryIterationDTO(DTO):
    """查询历史迭代。"""

    agent_id: str
    branch_id: str
    turn_id: str
    iteration: int
    through: int | None = None
    offset: int = 0


@dataclass(frozen=True, slots=True)
class AgentHistoryStateDTO(DTO):
    """查询历史状态。"""

    agent_id: str
    branch_id: str
    node_id: str | None = None
    through: int | None = None
    offset: int = 0


@dataclass(frozen=True, slots=True)
class AgentHistoryTurnDTO(DTO):
    """查询历史轮次。"""

    agent_id: str
    branch_id: str
    turn_id: str
    through: int | None = None
    offset: int = 0


@dataclass(frozen=True, slots=True)
class AgentListDTO(DTO):
    """列出可授权的实例。"""

    cursor: str | None = None


@dataclass(frozen=True, slots=True)
class AgentTurnAbortDTO(DTO):
    """终止轮次。"""

    agent_id: str
    branch_id: str
    turn_id: str | None = None
    delivery_id: str | None = None
    instance_id: str | None = None
    generation: int = 0
    request_id: str | None = None
    mode: str | None = None


@dataclass(frozen=True, slots=True)
class AgentTurnCompletionDTO(DTO):
    """提交轮次完成回执。"""

    address: dict
    summary: str | None = None


@dataclass(frozen=True, slots=True)
class AgentTurnPauseDTO(DTO):
    """暂停轮次。"""

    agent_id: str
    branch_id: str
    turn_id: str | None = None
    delivery_id: str | None = None
    instance_id: str | None = None
    generation: int = 0
    request_id: str | None = None
    mode: str | None = None


@dataclass(frozen=True, slots=True)
class AgentTurnResumeDTO(DTO):
    """继续轮次。"""

    agent_id: str
    branch_id: str
    turn_id: str | None = None
    delivery_id: str | None = None
    instance_id: str | None = None
    generation: int = 0
    request_id: str | None = None
    mode: str | None = None


@dataclass(frozen=True, slots=True)
class DeclareAbilityDTO(DTO):
    """声明受托能力。"""

    contract: str
    definition: dict


@dataclass(frozen=True, slots=True)
class ProjectAgentAbilityBindDTO(DTO):
    """在项目内绑定工具名。"""

    agent_id: str
    ref: dict
    name: str


@dataclass(frozen=True, slots=True)
class ProjectAgentAbilityGrantDTO(DTO):
    """在项目内授予能力。"""

    agent_id: str
    ref: dict


@dataclass(frozen=True, slots=True)
class ProjectAgentAbilityRevokeDTO(DTO):
    """在项目内撤销能力。"""

    agent_id: str
    ref: dict


@dataclass(frozen=True, slots=True)
class ProjectAgentAbilityUnbindDTO(DTO):
    """在项目内解除工具名绑定。"""

    agent_id: str
    name: str


@dataclass(frozen=True, slots=True)
class ProjectAgentAbilityUpdateMembersDTO(DTO):
    """在项目内更新实例成员。"""

    agent_id: str
    members: list


@dataclass(frozen=True, slots=True)
class ReadHumanInputDTO(DTO):
    """读取待答问题。"""

    agent_id: str
    branch_id: str
    turn_id: str


@dataclass(frozen=True, slots=True)
class RespondHumanInputDTO(DTO):
    """提交人工回答。"""

    agent_id: str
    branch_id: str
    turn_id: str
    request_id: str
    answers: list[dict] | None
