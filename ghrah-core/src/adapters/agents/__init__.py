"""Agent 领域的 Core 适配器。"""

from adapters.agents.commands import AgentCommandAdapter
from adapters.agents.queries import AgentChainQueryAdapter

__all__ = ["AgentChainQueryAdapter", "AgentCommandAdapter"]
