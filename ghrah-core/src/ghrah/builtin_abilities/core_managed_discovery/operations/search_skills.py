"""ghrah.core 0.2.0 的 search_skills 成员。"""

from ghrah.builtin_abilities.core_managed_discovery.discovery import Discovery
from ghrah.legacy.ability.package.library import AbilityLibrary
from ghrah.legacy.ability.records import JsonValue, ToolHandler
from ghrah.legacy.agents.entity.directory import AgentRun
from ghrah.legacy.core import Core


def handler(core: Core, library: AbilityLibrary) -> ToolHandler:
    """构造受管技能发现处理器。"""
    discovery = Discovery(core, library)

    async def search_skills(run: AgentRun, arguments: dict[str, JsonValue]) -> JsonValue:
        return await discovery.search_skills(run, arguments)

    return search_skills
