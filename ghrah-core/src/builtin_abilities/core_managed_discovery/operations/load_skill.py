"""ghrah.core 0.2.0 的 load_skill 成员。"""

from legacy.ability.package.library import AbilityLibrary
from legacy.ability.records import JsonValue, ToolHandler
from legacy.agents.entity.directory import AgentRun
from legacy.core import Core

from builtin_abilities.core_managed_discovery.discovery import Discovery


def handler(core: Core, library: AbilityLibrary) -> ToolHandler:
    """构造受管技能读取处理器。"""
    discovery = Discovery(core, library)

    async def load_skill(run: AgentRun, arguments: dict[str, JsonValue]) -> JsonValue:
        return await discovery.load_skill(run, arguments)

    return load_skill
