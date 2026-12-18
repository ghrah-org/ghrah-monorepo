"""按功能域分组的薄门面，只做上下文提取与转调。"""

from routing.facades.ability import AbilityFacade
from routing.facades.agent import AgentFacade
from routing.facades.executor import ExecutorFacade
from routing.facades.lifecycle import LifecycleFacade
from routing.facades.message import (
    MessageFacade,
    RoomFacade,
)
from routing.facades.project_agent import ProjectAgentFacade
from routing.facades.project_input import ProjectInputFacade

__all__ = [
    "AbilityFacade",
    "AgentFacade",
    "ExecutorFacade",
    "LifecycleFacade",
    "MessageFacade",
    "ProjectAgentFacade",
    "ProjectInputFacade",
    "RoomFacade",
]
