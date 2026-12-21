"""ghrah.core 0.1.0 的 branch_info 成员。"""

from ghrah.legacy.ability.package.library import AbilityLibrary
from ghrah.legacy.ability.records import JsonValue, ToolHandler
from ghrah.legacy.agents.entity.directory import AgentRun
from ghrah.legacy.core import Core


def handler(core: Core, _library: AbilityLibrary) -> ToolHandler:
    """构造返回当前 Agent 与活动分支的处理器。"""

    async def branch_info(run: AgentRun, _arguments: dict[str, JsonValue]) -> JsonValue:
        agent = core.agents.get(run.agent_id)
        return {
            "agent": {"name": agent.name, "branch_id": core.active_branch(run)},
            "environment": None,
            "environment_source": "当前 Core 未装配启动环境快照",
            "cluster": None,
        }

    return branch_info
