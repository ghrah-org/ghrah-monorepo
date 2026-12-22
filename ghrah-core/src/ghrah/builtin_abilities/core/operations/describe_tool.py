"""ghrah.core 0.1.0 的 describe_tool 成员。"""

from ghrah.builtin_abilities.core.operations._shared import argument_name, granted_tool
from ghrah.legacy.ability.package.library import AbilityLibrary
from ghrah.legacy.ability.records import JsonValue, ToolHandler
from ghrah.legacy.agents.entity.directory import AgentRun
from ghrah.legacy.core import Core


def handler(core: Core, library: AbilityLibrary) -> ToolHandler:
    """构造返回获授权工具契约的处理器。"""
    access = core.abilities

    async def describe_tool(run: AgentRun, arguments: dict[str, JsonValue]) -> JsonValue:
        name = argument_name(arguments)
        ref = next((item.ref for item in access.tools(run) if item.name == name), None)
        if ref is None:
            ref = granted_tool(access, library, run, name)
        member = library.member(ref)
        data = member["data"]
        return {
            "name": name,
            "package": ref.package,
            "description": data["description"],
            "input_schema": data["input_schema"],
            "output_schema": data["output_schema"],
            "effects": data["effects"],
            "available": member["executable"],
            "skills": [
                f"{ref.package}.{item.member}"
                for item in access.granted_members(run.agent_id)
                if item.package == ref.package and library.member_status(item) == "skill"
            ],
        }

    return describe_tool
