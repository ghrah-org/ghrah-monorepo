"""ghrah.core 0.1.0 多个成员共享的参数解析与授权查找。"""

from ghrah.legacy.ability.access import AbilityAccess
from ghrah.legacy.ability.package.library import AbilityLibrary
from ghrah.legacy.ability.records import JsonValue, ToolRef
from ghrah.legacy.agents.entity.directory import AgentRun
from ghrah.legacy.errors import CoreError


def argument_name(arguments: dict[str, JsonValue], key: str = "name") -> str:
    """读取必填的非空文本参数。"""
    name = arguments.get(key)
    if not isinstance(name, str) or not name:
        raise CoreError("INVALID_ARGUMENT", "需要能力成员名称")
    return name


def granted_tool(
    access: AbilityAccess, library: AbilityLibrary, run: AgentRun, name: str
) -> ToolRef:
    """在实时授权中解析唯一获授且可执行的工具成员。"""
    matches = []
    for ref in access.granted_members(run.agent_id):
        if name == f"{ref.package}.{ref.member}":
            state = library.state(ref)
            if state is not None and state.grantable and state.has_tool_entry:
                matches.append(ref)
    if len(matches) != 1:
        raise CoreError("ABILITY_DENIED", "没有唯一获授权的能力成员")
    return matches[0]
