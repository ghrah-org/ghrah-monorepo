"""Core 路由层的装配根：建门面、收显式路由并冻结分发器。"""

from collections.abc import Callable
from typing import Any

from ghrah.bootstrap.executor import executor_principal
from ghrah.entity import CallContext
from ghrah.entity.agent import AgentCaller
from ghrah.legacy.errors import CoreError
from ghrah.routing.dispatch import Dispatcher
from ghrah.routing.facades import (
    AbilityFacade,
    AgentFacade,
    ExecutorFacade,
    LifecycleFacade,
    MessageFacade,
    ProjectAgentFacade,
    ProjectInputFacade,
    RoomFacade,
)
from ghrah.routing.routes import (
    RouteSpec,
    build_routes,
)
from ghrah.service.agents import AgentManagerService
from ghrah.service.agents.management import ManagedAgentService
from ghrah.service.agents.project import ProjectAgentQueryService
from ghrah.service.agents.project_abilities import ProjectAbilityService
from ghrah.service.executor import ExecutorService
from ghrah.service.messages.rooms import RoomService


def build_dispatcher(
    *,
    caller: Any,
    abilities: Any,
    messages: Any,
    room_messages: RoomService,
    assets: Any,
    agent_manager: AgentManagerService,
    project_queries: ProjectAgentQueryService,
    project_abilities: ProjectAbilityService,
    require_owner: Callable[[str], None],
    managed_agents: ManagedAgentService,
    admissions: Any,
    executor_service: ExecutorService,
    identities: Any,
    config: dict[str, Any],
    service: str,
    model_inputs: Any,
    ask: Any = None,
    delegated_actions: dict[str, dict[str, str]] | None = None,
) -> Dispatcher:
    """把已有服务交给薄门面，显式收集全部路由后一次性冻结。"""
    administrator = config["administrator"]

    def agent_caller(context: CallContext) -> AgentCaller:
        try:
            grant = identities.grant(context.principal, "system", service)
        except ValueError as exc:
            raise CoreError("ACCESS_DENIED", str(exc)) from exc
        permissions = set(grant["allowed_actions"])
        mapping = (delegated_actions or {}).get(context.principal, {})
        permissions.update(mapped for key, mapped in mapping.items() if key in permissions)
        return AgentCaller(context.principal, frozenset(permissions), context.caller_domain_id)

    facades = (
        AbilityFacade(
            catalog=abilities.catalog,
            access=abilities.access,
            members=abilities.members,
            importer=abilities.importer,
        ),
        ExecutorFacade(executor_service, administrator, executor_principal),
        AgentFacade(
            caller=agent_caller,
            administrator=administrator,
            managed_agents=managed_agents,
            admissions=admissions,
        ),
        ProjectAgentFacade(agent_manager, project_queries, project_abilities, require_owner),
        MessageFacade(messages, ask),
        RoomFacade(room_messages, assets, require_owner),
        LifecycleFacade(
            publish=lambda arguments: abilities.publish(caller, arguments),
            administrator=administrator,
        ),
        ProjectInputFacade(model_inputs),
    )
    rows: list[RouteSpec] = []
    for facade in facades:
        rows.extend(facade.routes())
    return Dispatcher(build_routes(rows))
