"""ghrah.core 0.2.0 的 describe_tool 成员。"""

from legacy.ability.package.library import AbilityLibrary
from legacy.ability.records import JsonValue, ToolHandler
from legacy.agents.entity.directory import AgentRun
from legacy.core import Core

from builtin_abilities.core_managed_discovery.discovery import Discovery


def handler(core: Core, library: AbilityLibrary) -> ToolHandler:
    """构造受管工具契约查询处理器。"""
    discovery = Discovery(core, library)

    async def describe_tool(run: AgentRun, arguments: dict[str, JsonValue]) -> JsonValue:
        return await discovery.describe_tool(run, arguments)

    return describe_tool
