"""Core 的 Project Agent 执行链旧 Provider 门面：只做协议适配与结果信封转换。"""

from collections.abc import Callable
from functools import wraps
from typing import Any

from ghrah.ability_management.ability_api import AbilityApi
from ghrah.adapters.agents import AgentChainQueryAdapter, AgentCommandAdapter
from ghrah.entity.common import ActionOutcome
from ghrah.legacy.agents.service.scheduler import AgentScheduler
from ghrah.legacy.core import Core
from ghrah.project_runtime.manager_contract import (
    ABILITY_BIND,
    ABILITY_LIST,
    ABILITY_UPDATE_MEMBERS,
    BRANCH_COMPACT,
    BRANCH_COMPACTION_STATUS,
    BRANCH_CONFIGURATION,
    BRANCH_CONFIGURE,
    BRANCH_DEFAULT,
    BRANCH_UPDATE,
    CHAIN_BRANCHES,
    CHAIN_FORK,
    CHAIN_HISTORY,
    CHAIN_NODE,
    CHAIN_TOPOLOGY,
    CHAIN_TURN,
)
from ghrah.service.agents import AgentChainQueryService, AgentManagerService
from ghrah.service.agents.project_abilities import ProjectAbilityService
from ghrah_kernel.provider import ProviderResult


class AgentManager:
    """保留旧 Provider 构造方式，执行链管理逻辑全部委托应用服务。"""

    def __init__(
        self,
        core: Core,
        abilities: AbilityApi,
        execution: AgentScheduler | None,
        queries: AgentChainQueryService | None = None,
        service: AgentManagerService | None = None,
    ) -> None:
        self._abilities = ProjectAbilityService(abilities.members, abilities.access)
        self._service = service or AgentManagerService(
            queries=queries or AgentChainQueryService(AgentChainQueryAdapter(core)),
            commands=AgentCommandAdapter(core, execution),
            abilities=abilities.members,
        )

    def handlers(self) -> dict[str, Callable[..., ProviderResult]]:
        """登记管理读面、分支命令、轮次控制与能力成员操作。"""
        service = self._service
        return {
            CHAIN_BRANCHES: _provider_handler(service.branches),
            CHAIN_HISTORY: _provider_handler(service.history),
            CHAIN_NODE: _provider_handler(service.node),
            CHAIN_TOPOLOGY: _provider_handler(service.topology),
            CHAIN_TURN: _provider_handler(service.turn),
            CHAIN_FORK: _provider_handler(service.fork),
            BRANCH_DEFAULT: _provider_handler(service.default_branch),
            BRANCH_UPDATE: _provider_handler(service.update_branch),
            BRANCH_CONFIGURATION: _provider_handler(service.configuration),
            BRANCH_CONFIGURE: _provider_handler(service.configure),
            BRANCH_COMPACT: _provider_handler(service.compact_branch),
            BRANCH_COMPACTION_STATUS: _provider_handler(service.branch_compaction_status),
            ABILITY_LIST: _provider_handler(service.abilities),
            "project_agent_ability_grant": _provider_handler(self._abilities.grant),
            "project_agent_ability_revoke": _provider_handler(self._abilities.revoke),
            ABILITY_BIND: _provider_handler(self._abilities.bind),
            "project_agent_ability_unbind": _provider_handler(self._abilities.unbind),
            ABILITY_UPDATE_MEMBERS: _provider_handler(service.agent_ability_update_members),
        }


def _provider_handler(
    method: Callable[..., ActionOutcome],
) -> Callable[..., ProviderResult]:
    """把服务方法包装成保留精确调用签名的 Provider 处理器。"""

    @wraps(method)
    def invoke(*args: Any, **kwargs: Any) -> ProviderResult:
        return _provider(method(*args, **kwargs))

    return invoke


def _provider(outcome: ActionOutcome) -> ProviderResult:
    """把应用服务的中性结果信封适配为旧 Provider 结果。"""
    return ProviderResult(outcome.value, outcome.effect)
