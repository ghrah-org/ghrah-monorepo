"""项目 Agent 读面与控制动作的类型化输入 DTO。"""

from dataclasses import dataclass

from ghrah.entity.common import DTO


@dataclass(frozen=True, slots=True)
class ProjectAgentModelDTO(DTO):
    """读取项目 Agent 模型端点与配置修订的输入。"""

    agent_id: str


@dataclass(frozen=True, slots=True)
class ProjectAgentUsageDTO(DTO):
    """读取项目 Agent 模型用量的输入。"""

    agent_id: str
    window: str = "7d"
    room_id: str | None = None


@dataclass(frozen=True, slots=True)
class ProjectAgentBranchTranscriptDTO(DTO):
    """读取分支对话记录的输入。"""

    agent_id: str
    branch_id: str
    project_id: str | None = None
    room_id: str | None = None
    before: str | None = None


@dataclass(frozen=True, slots=True)
class ProjectAgentChainBranchesDTO(DTO):
    """读取分支目录的输入。"""

    agent_id: str
    cursor: str | None = None
    order: str = "id"


@dataclass(frozen=True, slots=True)
class ProjectAgentChainHistoryDTO(DTO):
    """读取链历史的输入。"""

    agent_id: str
    branch_id: str
    before: str | None = None
    limit: int = 20


@dataclass(frozen=True, slots=True)
class ProjectAgentChainNodeDTO(DTO):
    """读取链上单个节点的输入。"""

    agent_id: str
    node_id: str
    branch_id: str
    diagnostic_after: int = 0


@dataclass(frozen=True, slots=True)
class ProjectAgentChainTopologyDTO(DTO):
    """读取链拓扑的输入。"""

    agent_id: str
    branches: list


@dataclass(frozen=True, slots=True)
class ProjectAgentChainTurnDTO(DTO):
    """读取链上轮次信息的输入。"""

    agent_id: str
    branch_id: str
    turn_id: str
    project_id: str | None = None
    room_id: str | None = None
    before_step: str | None = None


@dataclass(frozen=True, slots=True)
class ProjectAgentAbilityListDTO(DTO):
    """读取项目 Agent 成员能力列表的输入。"""

    agent_id: str
    cursor: dict | None = None


@dataclass(frozen=True, slots=True)
class ProjectAgentChainForkDTO(DTO):
    """派生新分支的输入。"""

    agent_id: str
    branch_id: str
    node_id: str
    name: str
    request_id: str
    terminal_only: bool = False


@dataclass(frozen=True, slots=True)
class ProjectAgentBranchConfigurationDTO(DTO):
    """读取分支配置的输入。"""

    agent_id: str
    branch_id: str


@dataclass(frozen=True, slots=True)
class ProjectAgentBranchConfigureDTO(DTO):
    """修改分支配置的输入。"""

    agent_id: str
    branch_id: str
    expected_head: str
    configuration: dict
    request_id: str
    tool_selection: list[dict] | None = None
    tool_policy_editable: bool = True


@dataclass(frozen=True, slots=True)
class ProjectAgentBranchUpdateDTO(DTO):
    """更新分支元数据的输入。"""

    agent_id: str
    branch_id: str
    name: str | None = None
    expected_name: str | None = None
    archive: bool = False


@dataclass(frozen=True, slots=True)
class ProjectAgentTurnPauseDTO(DTO):
    """暂停轮次的输入。"""

    agent_id: str
    branch_id: str
    project_id: str | None = None
    room_id: str | None = None
    turn_id: str | None = None
    delivery_id: str | None = None
    instance_id: str | None = None
    generation: int = 0
    request_id: str | None = None
    mode: str | None = None


@dataclass(frozen=True, slots=True)
class ProjectAgentTurnResumeDTO(DTO):
    """恢复轮次的输入。"""

    agent_id: str
    branch_id: str
    project_id: str | None = None
    room_id: str | None = None
    turn_id: str | None = None
    delivery_id: str | None = None
    instance_id: str | None = None
    generation: int = 0
    request_id: str | None = None
    mode: str | None = None


@dataclass(frozen=True, slots=True)
class ProjectAgentTurnAbortDTO(DTO):
    """中止轮次的输入。"""

    agent_id: str
    branch_id: str
    project_id: str | None = None
    room_id: str | None = None
    turn_id: str | None = None
    delivery_id: str | None = None
    instance_id: str | None = None
    generation: int = 0
    request_id: str | None = None
    mode: str | None = None


@dataclass(frozen=True, slots=True)
class ProjectAgentBranchCompactDTO(DTO):
    """启动分支压缩的输入。"""

    agent_id: str
    branch_id: str
    expected_head: str
    request_id: str


@dataclass(frozen=True, slots=True)
class ProjectAgentBranchCompactionStatusDTO(DTO):
    """读取分支压缩状态的输入。"""

    agent_id: str
    branch_id: str
    request_id: str | None = None


@dataclass(frozen=True, slots=True)
class ProjectAgentBranchDefaultDTO(DTO):
    """读取或重置分支默认值的输入。"""

    agent_id: str
    branch_id: str | None = None


@dataclass(frozen=True, slots=True)
class ProjectAgentBranchDirectoryDTO(DTO):
    """读取项目 Agent 分支目录的输入。"""

    agent_id: str
    cursor: str | None = None
    branch_id: str | None = None
    order: str = "id"
