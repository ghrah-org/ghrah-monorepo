"""项目 Agent 读面与控制动作的薄门面。"""

from collections.abc import Callable
from typing import Any

from ghrah.entity import (
    ActionOutcome,
    CallContext,
    management,
)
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
    ProjectAgentUsageDTO,
)
from ghrah.routing.actions import Action
from ghrah.routing.facades.base import as_outcome
from ghrah.routing.routes import RouteSpec


class ProjectAgentFacade:
    """核对项目归属并转交具名查询、管理命令及成员服务。"""

    def __init__(
        self, manager: Any, queries: Any, abilities: Any, require_owner: Callable[[str], None]
    ) -> None:
        """所有项目动作共用 Subject 的归属校验。"""
        self._manager = manager
        self._queries = queries
        self._abilities = abilities
        self._require_owner = require_owner

    def routes(self) -> tuple[RouteSpec, ...]:
        """显式列出项目 Agent 动作路由；共享动作只登记一次。"""
        return (
            RouteSpec(
                Action.PROJECT_AGENT_ABILITY_BIND,
                management.ProjectAgentAbilityBindDTO,
                self.project_agent_ability_bind,
            ),
            RouteSpec(
                Action.PROJECT_AGENT_ABILITY_GRANT,
                management.ProjectAgentAbilityGrantDTO,
                self.project_agent_ability_grant,
            ),
            RouteSpec(
                Action.PROJECT_AGENT_ABILITY_REVOKE,
                management.ProjectAgentAbilityRevokeDTO,
                self.project_agent_ability_revoke,
            ),
            RouteSpec(
                Action.PROJECT_AGENT_ABILITY_UNBIND,
                management.ProjectAgentAbilityUnbindDTO,
                self.project_agent_ability_unbind,
            ),
            RouteSpec(
                Action.PROJECT_AGENT_ABILITY_UPDATE_MEMBERS,
                management.ProjectAgentAbilityUpdateMembersDTO,
                self.project_agent_ability_update_members,
            ),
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

    async def project_agent_model(
        self, context: CallContext, arguments: ProjectAgentModelDTO
    ) -> ActionOutcome:
        """读取项目 Agent 的模型端点与配置修订。"""
        self._require_owner(arguments.agent_id)
        return as_outcome(self._queries.model(**arguments.as_wire()), Action.PROJECT_AGENT_MODEL)

    async def project_agent_usage(
        self, context: CallContext, arguments: ProjectAgentUsageDTO
    ) -> ActionOutcome:
        """读取项目 Agent 的模型用量。"""
        self._require_owner(arguments.agent_id)
        return as_outcome(self._queries.usage(**arguments.as_wire()), Action.PROJECT_AGENT_USAGE)

    async def project_agent_branch_transcript(
        self, context: CallContext, arguments: ProjectAgentBranchTranscriptDTO
    ) -> ActionOutcome:
        """读取分支对话记录。"""
        self._require_owner(arguments.agent_id)
        return as_outcome(
            self._queries.branch_transcript(**arguments.as_wire()),
            Action.PROJECT_AGENT_BRANCH_TRANSCRIPT,
        )

    async def project_agent_chain_branches(
        self, context: CallContext, arguments: ProjectAgentChainBranchesDTO
    ) -> ActionOutcome:
        """读取分支目录。"""
        self._require_owner(arguments.agent_id)
        return as_outcome(
            self._manager.branches(**arguments.as_wire()), Action.PROJECT_AGENT_CHAIN_BRANCHES
        )

    async def project_agent_chain_history(
        self, context: CallContext, arguments: ProjectAgentChainHistoryDTO
    ) -> ActionOutcome:
        """读取链历史。"""
        self._require_owner(arguments.agent_id)
        return as_outcome(
            self._manager.history(**arguments.as_wire()), Action.PROJECT_AGENT_CHAIN_HISTORY
        )

    async def project_agent_chain_node(
        self, context: CallContext, arguments: ProjectAgentChainNodeDTO
    ) -> ActionOutcome:
        """读取链上的单个节点。"""
        self._require_owner(arguments.agent_id)
        return as_outcome(
            self._manager.node(**arguments.as_wire()), Action.PROJECT_AGENT_CHAIN_NODE
        )

    async def project_agent_chain_topology(
        self, context: CallContext, arguments: ProjectAgentChainTopologyDTO
    ) -> ActionOutcome:
        """读取链拓扑。"""
        self._require_owner(arguments.agent_id)
        return as_outcome(
            self._manager.topology(**arguments.as_wire()), Action.PROJECT_AGENT_CHAIN_TOPOLOGY
        )

    async def project_agent_chain_turn(
        self, context: CallContext, arguments: ProjectAgentChainTurnDTO
    ) -> ActionOutcome:
        """读取链上的轮次信息。"""
        self._require_owner(arguments.agent_id)
        return as_outcome(
            self._manager.turn(**arguments.as_wire()), Action.PROJECT_AGENT_CHAIN_TURN
        )

    async def project_agent_ability_list(
        self, context: CallContext, arguments: ProjectAgentAbilityListDTO
    ) -> ActionOutcome:
        """读取项目 Agent 的成员能力列表。"""
        self._require_owner(arguments.agent_id)
        return as_outcome(
            self._manager.abilities(**arguments.as_wire()), Action.PROJECT_AGENT_ABILITY_LIST
        )

    async def project_agent_chain_fork(
        self, context: CallContext, arguments: ProjectAgentChainForkDTO
    ) -> ActionOutcome:
        """派生一条新分支。"""
        self._require_owner(arguments.agent_id)
        return as_outcome(
            self._manager.fork(**arguments.as_wire()), Action.PROJECT_AGENT_CHAIN_FORK
        )

    async def project_agent_branch_configuration(
        self, context: CallContext, arguments: ProjectAgentBranchConfigurationDTO
    ) -> ActionOutcome:
        """读取分支配置。"""
        self._require_owner(arguments.agent_id)
        return as_outcome(
            self._manager.configuration(**arguments.as_wire()),
            Action.PROJECT_AGENT_BRANCH_CONFIGURATION,
        )

    async def project_agent_branch_configure(
        self, context: CallContext, arguments: ProjectAgentBranchConfigureDTO
    ) -> ActionOutcome:
        """修改分支配置。"""
        self._require_owner(arguments.agent_id)
        return as_outcome(
            self._manager.configure(**arguments.as_wire()), Action.PROJECT_AGENT_BRANCH_CONFIGURE
        )

    async def project_agent_branch_update(
        self, context: CallContext, arguments: ProjectAgentBranchUpdateDTO
    ) -> ActionOutcome:
        """更新分支元数据。"""
        self._require_owner(arguments.agent_id)
        return as_outcome(
            self._manager.update_branch(**arguments.as_wire()), Action.PROJECT_AGENT_BRANCH_UPDATE
        )

    async def project_agent_branch_compact(
        self, context: CallContext, arguments: ProjectAgentBranchCompactDTO
    ) -> ActionOutcome:
        """启动分支压缩。"""
        self._require_owner(arguments.agent_id)
        return as_outcome(
            self._manager.compact_branch(**arguments.as_wire()), Action.PROJECT_AGENT_BRANCH_COMPACT
        )

    async def project_agent_branch_compaction_status(
        self, context: CallContext, arguments: ProjectAgentBranchCompactionStatusDTO
    ) -> ActionOutcome:
        """读取分支压缩状态。"""
        self._require_owner(arguments.agent_id)
        return as_outcome(
            self._manager.branch_compaction_status(**arguments.as_wire()),
            Action.PROJECT_AGENT_BRANCH_COMPACTION_STATUS,
        )

    async def project_agent_branch_default(
        self, context: CallContext, arguments: ProjectAgentBranchDefaultDTO
    ) -> ActionOutcome:
        """读取或重置分支默认值。"""
        self._require_owner(arguments.agent_id)
        return as_outcome(
            self._manager.default_branch(**arguments.as_wire()), Action.PROJECT_AGENT_BRANCH_DEFAULT
        )

    async def project_agent_branch_directory(
        self, context: CallContext, arguments: ProjectAgentBranchDirectoryDTO
    ) -> ActionOutcome:
        """读取项目 Agent 的分支目录。"""
        self._require_owner(arguments.agent_id)
        return as_outcome(
            self._queries.branch_directory(**arguments.as_wire()),
            Action.PROJECT_AGENT_BRANCH_DIRECTORY,
        )

    async def project_agent_ability_bind(
        self, context: CallContext, arguments: management.ProjectAgentAbilityBindDTO
    ) -> ActionOutcome:
        """在项目内绑定工具名。"""
        self._require_owner(arguments.agent_id)
        return as_outcome(
            self._abilities.bind(**arguments.as_wire()), Action.PROJECT_AGENT_ABILITY_BIND
        )

    async def project_agent_ability_grant(
        self, context: CallContext, arguments: management.ProjectAgentAbilityGrantDTO
    ) -> ActionOutcome:
        """在项目内授予能力。"""
        self._require_owner(arguments.agent_id)
        return as_outcome(
            self._abilities.grant(**arguments.as_wire()), Action.PROJECT_AGENT_ABILITY_GRANT
        )

    async def project_agent_ability_revoke(
        self, context: CallContext, arguments: management.ProjectAgentAbilityRevokeDTO
    ) -> ActionOutcome:
        """在项目内撤销能力。"""
        self._require_owner(arguments.agent_id)
        return as_outcome(
            self._abilities.revoke(**arguments.as_wire()), Action.PROJECT_AGENT_ABILITY_REVOKE
        )

    async def project_agent_ability_unbind(
        self, context: CallContext, arguments: management.ProjectAgentAbilityUnbindDTO
    ) -> ActionOutcome:
        """在项目内解除工具名绑定。"""
        self._require_owner(arguments.agent_id)
        return as_outcome(
            self._abilities.unbind(**arguments.as_wire()), Action.PROJECT_AGENT_ABILITY_UNBIND
        )

    async def project_agent_ability_update_members(
        self, context: CallContext, arguments: management.ProjectAgentAbilityUpdateMembersDTO
    ) -> ActionOutcome:
        """在项目内更新实例成员。"""
        self._require_owner(arguments.agent_id)
        return as_outcome(
            self._manager.agent_ability_update_members(**arguments.as_wire()),
            Action.PROJECT_AGENT_ABILITY_UPDATE_MEMBERS,
        )
