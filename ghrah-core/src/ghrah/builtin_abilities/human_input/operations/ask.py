"""ghrah.human_input 0.1.0 的 ask 占位成员。"""

from ghrah.legacy.ability.package.library import AbilityLibrary
from ghrah.legacy.ability.records import JsonValue, ToolHandler, ToolOutcome
from ghrah.legacy.agents.entity.directory import AgentRun
from ghrah.legacy.core import Core
from ghrah.legacy.errors import CoreError


def handler(_core: Core, _library: AbilityLibrary) -> ToolHandler:
    """构造人类输入占位处理器，实际问答由受管轮次驱动。"""

    async def ask(_run: AgentRun, _arguments: dict[str, JsonValue]) -> ToolOutcome:
        raise CoreError("HUMAN_INPUT_UNAVAILABLE", "Ask 需要受管轮次和可用的人类输入渠道")

    return ask
