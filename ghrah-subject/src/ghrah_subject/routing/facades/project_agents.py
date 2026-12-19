"""项目 Agent 创建的唯一业务入口。"""

from ...entity.common import CallContext
from ...entity.project_agents import ProjectAgentCreateInputDTO, ProjectAgentCreateOutputDTO
from ...service.project_agents.creation import AgentCreation
from ..actions import Action, implements


class ProjectAgentFacade:
    def __init__(self, service: AgentCreation) -> None:
        self._service = service

    @implements(Action.PROJECT_AGENT_CREATE)
    async def create(
        self, ctx: CallContext, request: ProjectAgentCreateInputDTO
    ) -> ProjectAgentCreateOutputDTO:
        """主体由上下文提供，项目路径已在入口核对。"""
        return await self._service.create(ctx, request)
