"""ghrah.core 0.2.0 的 search_tools 成员。"""

from legacy.ability.package.library import AbilityLibrary
from legacy.ability.records import JsonValue, ToolHandler
from legacy.agents.entity.directory import AgentRun
from legacy.core import Core

from builtin_abilities.core_managed_discovery.discovery import Discovery


def handler(core: Core, library: AbilityLibrary) -> ToolHandler:
    """构造受管工具发现处理器。"""
    discovery = Discovery(core, library)

    async def search_tools(run: AgentRun, arguments: dict[str, JsonValue]) -> JsonValue:
        return await discovery.search_tools(run, arguments)

    return search_tools
