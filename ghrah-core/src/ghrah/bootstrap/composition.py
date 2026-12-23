"""Core 路由层的装配根：建门面、收显式路由并冻结分发器。"""

from typing import Any

from ghrah.routing.dispatch import Dispatcher
from ghrah.routing.facades import (
    AbilityFacade,
    AgentFacade,
    AuthorityFacade,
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


def build_dispatcher(
    *,
    caller: Any,
    abilities: Any,
    authority: Any,
    messages: Any,
    room_messages: Any,
    assets: Any,
    agents: Any,
    agent_provider: Any,
    admissions: Any,
    registry: Any,
    identities: Any,
    config: dict[str, Any],
    service: str,
    model_inputs: Any,
) -> Dispatcher:
    """把已有服务交给薄门面，显式收集全部路由后一次性冻结。"""
    administrator = config["administrator"]
    facades = (
        AbilityFacade(abilities),
        AuthorityFacade(
            authority,
            getattr(getattr(abilities, "library", None), "captured_versions", lambda: ()),
        ),
        ExecutorFacade(registry, config),
        AgentFacade(
            identities=identities,
            config=config,
            service=service,
            agent_provider=agent_provider,
            admissions=admissions,
        ),
        ProjectAgentFacade(agents),
        MessageFacade(messages),
        RoomFacade(room_messages, assets),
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
