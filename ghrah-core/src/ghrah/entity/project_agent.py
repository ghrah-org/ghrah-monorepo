"""项目 Agent 读面与控制动作的类型化输入 DTO。"""

from dataclasses import dataclass

from ghrah.entity.common import InputDTO


@dataclass(frozen=True, slots=True)
class ProjectAgentModelInputDTO(InputDTO):
    """读取项目 Agent 模型端点与配置修订的输入。"""

    agent_id: str


@dataclass(frozen=True, slots=True)
class ProjectAgentUsageInputDTO(InputDTO):
    """读取项目 Agent 模型用量的输入。"""

    agent_id: str
    window: str = "7d"
    room_id: str | None = None


@dataclass(frozen=True, slots=True)
class ProjectAgentBranchTranscriptInputDTO(InputDTO):
    """读取分支对话记录的输入。"""

    agent_id: str
    branch_id: str
    project_id: str | None = None
    room_id: str | None = None
    before: str | None = None


@dataclass(frozen=True, slots=True)
class ProjectAgentChainBranchesInputDTO(InputDTO):
    """读取分支目录的输入。"""

    agent_id: str
    cursor: str | None = None
    order: str = "id"


@dataclass(frozen=True, slots=True)
class ProjectAgentChainHistoryInputDTO(InputDTO):
    """读取链历史的输入。"""

    agent_id: str
    branch_id: str
    before: str | None = None
    limit: int = 20


@dataclass(frozen=True, slots=True)
class ProjectAgentChainNodeInputDTO(InputDTO):
    """读取链上单个节点的输入。"""

    agent_id: str
    node_id: str
    branch_id: str
    diagnostic_after: int = 0


@dataclass(frozen=True, slots=True)
class ProjectAgentChainTopologyInputDTO(InputDTO):
    """读取链拓扑的输入。"""

    agent_id: str
    branches: list


@dataclass(frozen=True, slots=True)
class ProjectAgentChainTurnInputDTO(InputDTO):
    """读取链上轮次信息的输入。"""

    agent_id: str
    branch_id: str
    turn_id: str
    project_id: str | None = None
    room_id: str | None = None
    before_step: str | None = None


@dataclass(frozen=True, slots=True)
class ProjectAgentAbilityListInputDTO(InputDTO):
    """读取项目 Agent 成员能力列表的输入。"""

    agent_id: str
    cursor: dict | None = None


@dataclass(frozen=True, slots=True)
class ProjectAgentChainForkInputDTO(InputDTO):
    """派生新分支的输入。"""

    agent_id: str
    branch_id: str
    node_id: str
    name: str
    request_id: str
    terminal_only: bool = False


@dataclass(frozen=True, slots=True)
class ProjectAgentBranchConfigurationInputDTO(InputDTO):
    """读取分支配置的输入。"""

    agent_id: str
    branch_id: str


@dataclass(frozen=True, slots=True)
class ProjectAgentBranchConfigureInputDTO(InputDTO):
    """修改分支配置的输入。"""

    agent_id: str
    branch_id: str
    expected_head: str
    configuration: dict
    request_id: str
    tool_selection: list[dict] | None = None
    tool_policy_editable: bool = True


@dataclass(frozen=True, slots=True)
class ProjectAgentBranchUpdateInputDTO(InputDTO):
    """更新分支元数据的输入。"""

    agent_id: str
    branch_id: str
    name: str | None = None
    expected_name: str | None = None
    archive: bool = False


@dataclass(frozen=True, slots=True)
class ProjectAgentTurnPauseInputDTO(InputDTO):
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
class ProjectAgentTurnResumeInputDTO(InputDTO):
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
class ProjectAgentTurnAbortInputDTO(InputDTO):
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
class ProjectAgentBranchCompactInputDTO(InputDTO):
    """启动分支压缩的输入。"""

    agent_id: str
    branch_id: str
    expected_head: str
    request_id: str


@dataclass(frozen=True, slots=True)
class ProjectAgentBranchCompactionStatusInputDTO(InputDTO):
    """读取分支压缩状态的输入。"""

    agent_id: str
    branch_id: str
    request_id: str | None = None


@dataclass(frozen=True, slots=True)
class ProjectAgentBranchDefaultInputDTO(InputDTO):
    """读取或重置分支默认值的输入。"""

    agent_id: str
    branch_id: str | None = None


@dataclass(frozen=True, slots=True)
class ProjectAgentBranchDirectoryInputDTO(InputDTO):
    """读取项目 Agent 分支目录的输入。"""

    agent_id: str
    cursor: str | None = None
    branch_id: str | None = None
    order: str = "id"
