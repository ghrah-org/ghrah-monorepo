"""ghrah.core 0.1.0 的 search_tools 成员。"""

from ghrah.legacy.ability.package.library import AbilityLibrary
from ghrah.legacy.ability.records import JsonValue, ToolHandler
from ghrah.legacy.agents.entity.directory import AgentRun
from ghrah.legacy.core import Core


def handler(core: Core, library: AbilityLibrary) -> ToolHandler:
    """构造列出获授权但尚未绑定工具的处理器。"""
    access = core.abilities

    async def search_tools(run: AgentRun, _arguments: dict[str, JsonValue]) -> JsonValue:
        bound = {tool.ref for tool in access.authorized_tools(run.agent_id)}
        matches = []
        for ref in access.granted_members(run.agent_id):
            state = library.state(ref)
            if ref in bound or state is None or not (state.grantable and state.has_tool_entry):
                continue
            data = library.member(ref)["data"]
            member = f"{ref.package}.{ref.member}"
            matches.append(
                {
                    "name": member,
                    "member": member,
                    "package": ref.package,
                    "title": data["title"],
                    "description": data["description"],
                    "available": state.executable,
                }
            )
        return {
            "status": "ok" if matches else "empty",
            "data": matches,
            "reason": "" if matches else "暂无获授权但尚未绑定的工具",
        }

    return search_tools
