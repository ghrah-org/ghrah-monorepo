"""受信 Subject 与 Init 调用的 Core Project Agent 端口。"""

from inspect import signature

from ghrah.ability_management.ability_api import AbilityApi
from ghrah.adapters.agents.project import ProjectAgentQueryAdapter
from ghrah.legacy.ability.package.library import AbilityLibrary
from ghrah.legacy.agents.service.scheduler import AgentScheduler
from ghrah.legacy.core import Core
from ghrah.legacy.errors import CoreError
from ghrah.project_runtime.agent_manager import AgentManager, _provider_handler
from ghrah.project_runtime.contracts import SUBJECT_PRINCIPAL
from ghrah.project_runtime.manager_contract import (
    BRANCH_DIRECTORY,
    BRANCH_TRANSCRIPT,
    PROJECT_AGENT_ACTIONS,
)
from ghrah.service.agents import AgentChainQueryService
from ghrah.service.agents.project import ProjectAgentQueryService
from ghrah_kernel.provider import ProviderResult

ACTIONS = PROJECT_AGENT_ACTIONS


class ProjectAgents:
    """将 Core 持久身份与 Init 核定的 Agent 运行实例衔接。"""

    def __init__(
        self,
        core: Core,
        library: AbilityLibrary,
        *,
        abilities: AbilityApi | None = None,
        scheduler: AgentScheduler | None = None,
        queries: AgentChainQueryService | None = None,
    ) -> None:
        self._core = core
        views = ProjectAgentQueryService(ProjectAgentQueryAdapter(core))
        self.model = _provider_handler(views.model)
        self.usage = _provider_handler(views.usage)
        self.branch_directory = _provider_handler(views.branch_directory)
        self.branch_transcript = _provider_handler(views.branch_transcript)
        self._handlers = {
            "project_agent_model": self.model,
            "project_agent_usage": self.usage,
            BRANCH_TRANSCRIPT: self.branch_transcript,
        }
        self._handlers.update(
            AgentManager(
                core,
                abilities or AbilityApi(core, library),
                scheduler,
                queries=queries,
            ).handlers()
        )
        self._handlers[BRANCH_DIRECTORY] = self.branch_directory

    def invoke(self, action: str, arguments: dict) -> ProviderResult:
        """严格分发受信 Agent 请求。"""
        handler = self._handlers[action]
        try:
            signature(handler).bind(**arguments)
        except TypeError as exc:
            raise CoreError("INVALID_ARGUMENT", "Core Agent 请求参数无效") from exc
        if "agent_id" in arguments:
            self._core.agents.require_owner(SUBJECT_PRINCIPAL, arguments["agent_id"])
        return handler(**arguments)
