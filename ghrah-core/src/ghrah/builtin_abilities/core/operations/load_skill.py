"""ghrah.core 0.1.0 的 load_skill 成员。"""

from ghrah.builtin_abilities.core.operations._shared import argument_name
from ghrah.legacy.ability.package.library import AbilityLibrary
from ghrah.legacy.ability.records import JsonValue, ToolHandler
from ghrah.legacy.agents.entity.directory import AgentRun
from ghrah.legacy.core import Core
from ghrah.legacy.errors import CoreError


def handler(_core: Core, library: AbilityLibrary) -> ToolHandler:
    """构造读取获授权 Skill 正文的处理器。"""

    async def load_skill(run: AgentRun, arguments: dict[str, JsonValue]) -> JsonValue:
        path = arguments.get("path")
        if path is not None and not isinstance(path, str):
            raise CoreError("INVALID_ARGUMENT", "技能路径必须是字符串")
        return library.resolve_skill(run.agent_id, argument_name(arguments, "full_name"), path)

    return load_skill
