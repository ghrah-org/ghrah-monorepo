"""项目 Agent 读面与控制动作的薄门面。"""

from typing import Any

from ghrah.entity import (
    ActionOutcome,
    CallContext,
)
from ghrah.entity.agent import AgentAbilityUpdateMembersDTO
from ghrah.entity.common import DTO
from ghrah.entity.project_agent import (
    ProjectAgentAbilityListDTO,
    ProjectAgentBranchCompactDTO,
    ProjectAgentBranchCompactionStatusDTO,
    ProjectAgentBranchConfigurationDTO,
    ProjectAgentBranchConfigureDTO,
    ProjectAgentBranchDefaultDTO,
    ProjectAgentBranchDirectoryDTO,
    ProjectAgentBranchTranscriptDTO,
    ProjectAgentBranchUpdateDTO,
    ProjectAgentChainBranchesDTO,
    ProjectAgentChainForkDTO,
    ProjectAgentChainHistoryDTO,
    ProjectAgentChainNodeDTO,
    ProjectAgentChainTopologyDTO,
    ProjectAgentChainTurnDTO,
    ProjectAgentModelDTO,
    ProjectAgentTurnAbortDTO,
    ProjectAgentTurnPauseDTO,
    ProjectAgentTurnResumeDTO,
    ProjectAgentUsageDTO,
)
from ghrah.routing.actions import Action
from ghrah.routing.facades.base import as_outcome
from ghrah.routing.routes import RouteSpec


class ProjectAgentFacade:
    """转调 ProjectAgents 的受信项目作用域入口。"""

    def __init__(self, agents: Any) -> None:
        """注入项目 Agent 服务。"""
        self._agents = agents

    def routes(self) -> tuple[RouteSpec, ...]:
        """显式列出项目 Agent 动作路由；共享动作只登记一次。"""
        return (
            RouteSpec(
                Action.PROJECT_AGENT_MODEL,
                ProjectAgentModelDTO,
                self.project_agent_model,
            ),
            RouteSpec(
                Action.PROJECT_AGENT_USAGE,
                ProjectAgentUsageDTO,
                self.project_agent_usage,
            ),
            RouteSpec(
                Action.PROJECT_AGENT_BRANCH_TRANSCRIPT,
                ProjectAgentBranchTranscriptDTO,
                self.project_agent_branch_transcript,
            ),
            RouteSpec(
                Action.PROJECT_AGENT_CHAIN_BRANCHES,
                ProjectAgentChainBranchesDTO,
                self.project_agent_chain_branches,
            ),
            RouteSpec(
                Action.PROJECT_AGENT_CHAIN_HISTORY,
                ProjectAgentChainHistoryDTO,
                self.project_agent_chain_history,
            ),
            RouteSpec(
                Action.PROJECT_AGENT_CHAIN_NODE,
                ProjectAgentChainNodeDTO,
                self.project_agent_chain_node,
            ),
            RouteSpec(
                Action.PROJECT_AGENT_CHAIN_TOPOLOGY,
                ProjectAgentChainTopologyDTO,
                self.project_agent_chain_topology,
            ),
            RouteSpec(
                Action.PROJECT_AGENT_CHAIN_TURN,
                ProjectAgentChainTurnDTO,
                self.project_agent_chain_turn,
            ),
            RouteSpec(
                Action.PROJECT_AGENT_ABILITY_LIST,
                ProjectAgentAbilityListDTO,
                self.project_agent_ability_list,
            ),
            RouteSpec(
                Action.AGENT_ABILITY_UPDATE_MEMBERS,
                AgentAbilityUpdateMembersDTO,
                self.agent_ability_update_members,
            ),
            RouteSpec(
                Action.PROJECT_AGENT_CHAIN_FORK,
                ProjectAgentChainForkDTO,
                self.project_agent_chain_fork,
            ),
            RouteSpec(
                Action.PROJECT_AGENT_BRANCH_CONFIGURATION,
                ProjectAgentBranchConfigurationDTO,
                self.project_agent_branch_configuration,
            ),
            RouteSpec(
                Action.PROJECT_AGENT_BRANCH_CONFIGURE,
                ProjectAgentBranchConfigureDTO,
                self.project_agent_branch_configure,
            ),
            RouteSpec(
                Action.PROJECT_AGENT_BRANCH_UPDATE,
                ProjectAgentBranchUpdateDTO,
                self.project_agent_branch_update,
            ),
            RouteSpec(
                Action.PROJECT_AGENT_TURN_PAUSE,
                ProjectAgentTurnPauseDTO,
                self.project_agent_turn_pause,
            ),
            RouteSpec(
                Action.PROJECT_AGENT_TURN_RESUME,
                ProjectAgentTurnResumeDTO,
                self.project_agent_turn_resume,
            ),
            RouteSpec(
                Action.PROJECT_AGENT_TURN_ABORT,
                ProjectAgentTurnAbortDTO,
                self.project_agent_turn_abort,
            ),
            RouteSpec(
                Action.PROJECT_AGENT_BRANCH_COMPACT,
                ProjectAgentBranchCompactDTO,
                self.project_agent_branch_compact,
            ),
            RouteSpec(
                Action.PROJECT_AGENT_BRANCH_COMPACTION_STATUS,
                ProjectAgentBranchCompactionStatusDTO,
                self.project_agent_branch_compaction_status,
            ),
            RouteSpec(
                Action.PROJECT_AGENT_BRANCH_DEFAULT,
                ProjectAgentBranchDefaultDTO,
                self.project_agent_branch_default,
            ),
            RouteSpec(
                Action.PROJECT_AGENT_BRANCH_DIRECTORY,
                ProjectAgentBranchDirectoryDTO,
                self.project_agent_branch_directory,
            ),
        )

    def _invoke(self, action: Action, arguments: DTO) -> ActionOutcome:
        return as_outcome(self._agents.invoke(action.value, dict(arguments.as_wire())), action)

    async def project_agent_model(
        self, context: CallContext, arguments: ProjectAgentModelDTO
    ) -> ActionOutcome:
        """读取项目 Agent 的模型端点与配置修订。"""
        return self._invoke(Action.PROJECT_AGENT_MODEL, arguments)

    async def project_agent_usage(
        self, context: CallContext, arguments: ProjectAgentUsageDTO
    ) -> ActionOutcome:
        """读取项目 Agent 的模型用量。"""
        return self._invoke(Action.PROJECT_AGENT_USAGE, arguments)

    async def project_agent_branch_transcript(
        self, context: CallContext, arguments: ProjectAgentBranchTranscriptDTO
    ) -> ActionOutcome:
        """读取分支对话记录。"""
        return self._invoke(Action.PROJECT_AGENT_BRANCH_TRANSCRIPT, arguments)

    async def project_agent_chain_branches(
        self, context: CallContext, arguments: ProjectAgentChainBranchesDTO
    ) -> ActionOutcome:
        """读取分支目录。"""
        return self._invoke(Action.PROJECT_AGENT_CHAIN_BRANCHES, arguments)

    async def project_agent_chain_history(
        self, context: CallContext, arguments: ProjectAgentChainHistoryDTO
    ) -> ActionOutcome:
        """读取链历史。"""
        return self._invoke(Action.PROJECT_AGENT_CHAIN_HISTORY, arguments)

    async def project_agent_chain_node(
        self, context: CallContext, arguments: ProjectAgentChainNodeDTO
    ) -> ActionOutcome:
        """读取链上的单个节点。"""
        return self._invoke(Action.PROJECT_AGENT_CHAIN_NODE, arguments)

    async def project_agent_chain_topology(
        self, context: CallContext, arguments: ProjectAgentChainTopologyDTO
    ) -> ActionOutcome:
        """读取链拓扑。"""
        return self._invoke(Action.PROJECT_AGENT_CHAIN_TOPOLOGY, arguments)

    async def project_agent_chain_turn(
        self, context: CallContext, arguments: ProjectAgentChainTurnDTO
    ) -> ActionOutcome:
        """读取链上的轮次信息。"""
        return self._invoke(Action.PROJECT_AGENT_CHAIN_TURN, arguments)

    async def project_agent_ability_list(
        self, context: CallContext, arguments: ProjectAgentAbilityListDTO
    ) -> ActionOutcome:
        """读取项目 Agent 的成员能力列表。"""
        return self._invoke(Action.PROJECT_AGENT_ABILITY_LIST, arguments)

    async def agent_ability_update_members(
        self, context: CallContext, arguments: AgentAbilityUpdateMembersDTO
    ) -> ActionOutcome:
        """更新项目 Agent 的成员授权，与 ability 场景共享这一条实现。"""
        return self._invoke(Action.AGENT_ABILITY_UPDATE_MEMBERS, arguments)

    async def project_agent_chain_fork(
        self, context: CallContext, arguments: ProjectAgentChainForkDTO
    ) -> ActionOutcome:
        """派生一条新分支。"""
        return self._invoke(Action.PROJECT_AGENT_CHAIN_FORK, arguments)

    async def project_agent_branch_configuration(
        self, context: CallContext, arguments: ProjectAgentBranchConfigurationDTO
    ) -> ActionOutcome:
        """读取分支配置。"""
        return self._invoke(Action.PROJECT_AGENT_BRANCH_CONFIGURATION, arguments)

    async def project_agent_branch_configure(
        self, context: CallContext, arguments: ProjectAgentBranchConfigureDTO
    ) -> ActionOutcome:
        """修改分支配置。"""
        return self._invoke(Action.PROJECT_AGENT_BRANCH_CONFIGURE, arguments)

    async def project_agent_branch_update(
        self, context: CallContext, arguments: ProjectAgentBranchUpdateDTO
    ) -> ActionOutcome:
        """更新分支元数据。"""
        return self._invoke(Action.PROJECT_AGENT_BRANCH_UPDATE, arguments)

    async def project_agent_turn_pause(
        self, context: CallContext, arguments: ProjectAgentTurnPauseDTO
    ) -> ActionOutcome:
        """暂停一个轮次。"""
        return self._invoke(Action.PROJECT_AGENT_TURN_PAUSE, arguments)

    async def project_agent_turn_resume(
        self, context: CallContext, arguments: ProjectAgentTurnResumeDTO
    ) -> ActionOutcome:
        """恢复一个轮次。"""
        return self._invoke(Action.PROJECT_AGENT_TURN_RESUME, arguments)

    async def project_agent_turn_abort(
        self, context: CallContext, arguments: ProjectAgentTurnAbortDTO
    ) -> ActionOutcome:
        """中止一个轮次。"""
        return self._invoke(Action.PROJECT_AGENT_TURN_ABORT, arguments)

    async def project_agent_branch_compact(
        self, context: CallContext, arguments: ProjectAgentBranchCompactDTO
    ) -> ActionOutcome:
        """启动分支压缩。"""
        return self._invoke(Action.PROJECT_AGENT_BRANCH_COMPACT, arguments)

    async def project_agent_branch_compaction_status(
        self, context: CallContext, arguments: ProjectAgentBranchCompactionStatusDTO
    ) -> ActionOutcome:
        """读取分支压缩状态。"""
        return self._invoke(Action.PROJECT_AGENT_BRANCH_COMPACTION_STATUS, arguments)

    async def project_agent_branch_default(
        self, context: CallContext, arguments: ProjectAgentBranchDefaultDTO
    ) -> ActionOutcome:
        """读取或重置分支默认值。"""
        return self._invoke(Action.PROJECT_AGENT_BRANCH_DEFAULT, arguments)

    async def project_agent_branch_directory(
        self, context: CallContext, arguments: ProjectAgentBranchDirectoryDTO
    ) -> ActionOutcome:
        """读取项目 Agent 的分支目录。"""
        return self._invoke(Action.PROJECT_AGENT_BRANCH_DIRECTORY, arguments)
