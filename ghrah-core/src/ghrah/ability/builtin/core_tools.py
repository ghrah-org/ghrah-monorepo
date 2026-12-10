"""由现有 Core 领域服务直接实现的内核件成员。"""

from collections.abc import Mapping

from ghrah.ability.records import JsonValue, ToolHandler, ToolOutcome, ToolRef
from ghrah.agents.ask import ASK
from ghrah.agents.directory import AgentRun
from ghrah.agents.termination import TurnCompletion
from ghrah.core import Core
from ghrah.errors import CoreError

from ..package.library import AbilityLibrary


def _name(arguments: dict[str, JsonValue], key: str = "name") -> str:
    name = arguments.get(key)
    if not isinstance(name, str) or not name:
        raise CoreError("INVALID_ARGUMENT", "需要能力成员名称")
    return name


def core_tools(core: Core, library: AbilityLibrary) -> Mapping[ToolRef, ToolHandler]:
    """装配会话查询、发现、绑定与技能读取。"""
    access = core.abilities

    def granted_tool(run: AgentRun, name: str) -> ToolRef:
        matches = []
        for ref in access.granted_members(run.agent_id):
            if name == f"{ref.package}.{ref.member}":
                state = library.state(ref)
                if state is not None and state.grantable and state.has_tool_entry:
                    matches.append(ref)
        if len(matches) != 1:
            raise CoreError("ABILITY_DENIED", "没有唯一获授权的能力成员")
        return matches[0]

    def names(run: AgentRun) -> list[str]:
        return [tool.name for tool in access.tools(run)]

    async def session_info(run: AgentRun, _arguments: dict[str, JsonValue]) -> JsonValue:
        agent = core.agents.get(run.agent_id)
        return {
            "agent": {"name": agent.name, "session_id": core.active_session(run)},
            "environment": None,
            "environment_source": "当前 Core 未装配启动环境快照",
            "cluster": None,
        }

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

    async def describe_tool(run: AgentRun, arguments: dict[str, JsonValue]) -> JsonValue:
        name = _name(arguments)
        ref = next((item.ref for item in access.tools(run) if item.name == name), None)
        if ref is None:
            ref = granted_tool(run, name)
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

    async def bind_member(run: AgentRun, arguments: dict[str, JsonValue]) -> JsonValue:
        name = _name(arguments)
        ref = granted_tool(run, name)
        state = library.state(ref)
        if state is None or not state.bindable:
            raise CoreError("TOOL_UNAVAILABLE", "能力成员没有可绑定的执行器")
        access.bind(run.agent_id, name, ref)
        return {"name": name, "bound": names(run)}

    async def unbind_member(run: AgentRun, arguments: dict[str, JsonValue]) -> JsonValue:
        name = _name(arguments)
        access.unbind(run.agent_id, name)
        return {"name": name, "bound": names(run)}

    async def execute_tool(run: AgentRun, arguments: dict[str, JsonValue]) -> ToolOutcome:
        name = _name(arguments)
        params = arguments.get("arguments")
        if not isinstance(params, dict):
            raise CoreError("INVALID_ARGUMENT", "工具参数必须是对象")
        ref = next((item.ref for item in access.tools(run) if item.name == name), None)
        if ref is None:
            ref = granted_tool(run, name)
        if (ref.package, ref.member) == ("ghrah.core", "execute_tool"):
            raise CoreError("INVALID_ARGUMENT", "execute_tool 无法调用自身")
        return await access.execute_granted(run, ref, params)

    async def load_skill(run: AgentRun, arguments: dict[str, JsonValue]) -> JsonValue:
        path = arguments.get("path")
        if path is not None and not isinstance(path, str):
            raise CoreError("INVALID_ARGUMENT", "技能路径必须是字符串")
        return library.resolve_skill(run.agent_id, _name(arguments, "full_name"), path)

    async def end_task(run: AgentRun, arguments: dict[str, JsonValue]) -> TurnCompletion:
        replies = core.active_reply(run)
        if replies is None:
            raise CoreError("TOOL_UNAVAILABLE", "结束任务须在活动轮次内调用")
        summary = arguments.get("summary")
        if arguments.keys() - {"summary"} or (summary is not None and not isinstance(summary, str)):
            raise CoreError("INVALID_ARGUMENT", "任务摘要须为文本")
        current, previous = replies
        for value in (current, summary, previous):
            if value and value.strip():
                return TurnCompletion(value)
        return TurnCompletion("Task completed")

    async def ask(_run: AgentRun, _arguments: dict[str, JsonValue]) -> JsonValue:
        raise CoreError("HUMAN_INPUT_UNAVAILABLE", "Ask 需要受管轮次和可用的人类输入渠道")

    return {
        ASK: ask,
        **{
            ToolRef("ghrah.core", "0.1.0", handler.__name__): handler
            for handler in (
                session_info,
                search_tools,
                describe_tool,
                bind_member,
                unbind_member,
                execute_tool,
                load_skill,
                end_task,
            )
        },
    }
