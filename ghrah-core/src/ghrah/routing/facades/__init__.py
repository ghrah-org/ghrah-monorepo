"""按功能域分组的薄门面，只做上下文提取与转调。"""

from ghrah.routing.facades.ability import AbilityFacade
from ghrah.routing.facades.agent import AgentFacade
from ghrah.routing.facades.authority import AuthorityFacade
from ghrah.routing.facades.executor import ExecutorFacade
from ghrah.routing.facades.lifecycle import LifecycleFacade
from ghrah.routing.facades.message import (
    MessageFacade,
    RoomFacade,
)
from ghrah.routing.facades.project_agent import ProjectAgentFacade
from ghrah.routing.facades.project_input import ProjectInputFacade

__all__ = [
    "AbilityFacade",
    "AgentFacade",
    "AuthorityFacade",
    "ExecutorFacade",
    "LifecycleFacade",
    "MessageFacade",
    "ProjectAgentFacade",
    "ProjectInputFacade",
    "RoomFacade",
]
