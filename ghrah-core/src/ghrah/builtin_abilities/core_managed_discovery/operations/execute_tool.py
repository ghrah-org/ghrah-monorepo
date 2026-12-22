"""ghrah.core 0.2.0 的 execute_tool 占位成员。"""

from ghrah.legacy.ability.package.library import AbilityLibrary
from ghrah.legacy.ability.records import JsonValue, ToolHandler, ToolOutcome
from ghrah.legacy.agents.entity.directory import AgentRun
from ghrah.legacy.core import Core
from ghrah.legacy.errors import CoreError


def handler(_core: Core, _library: AbilityLibrary) -> ToolHandler:
    """构造按需调用占位处理器，实际调用由受管账本执行。"""

    async def execute_tool(_run: AgentRun, _arguments: dict[str, JsonValue]) -> ToolOutcome:
        raise CoreError("ABILITY_DENIED", "按需调用需要受管账本及精确目标")

    return execute_tool
