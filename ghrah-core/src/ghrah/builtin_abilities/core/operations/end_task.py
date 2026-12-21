"""ghrah.core 0.1.0 的 end_task 成员。"""

from ghrah.legacy.ability.package.library import AbilityLibrary
from ghrah.legacy.ability.records import JsonValue, ToolHandler, ToolOutcome
from ghrah.legacy.agents.entity.directory import AgentRun
from ghrah.legacy.agents.entity.termination import TurnCompletion
from ghrah.legacy.agents.service.termination import completion_text
from ghrah.legacy.core import Core
from ghrah.legacy.errors import CoreError


def handler(core: Core, _library: AbilityLibrary) -> ToolHandler:
    """构造结束当前任务并生成完成文本的处理器。"""

    async def end_task(run: AgentRun, arguments: dict[str, JsonValue]) -> ToolOutcome:
        replies = core.active_reply(run)
        if replies is None:
            raise CoreError("TOOL_UNAVAILABLE", "结束任务须在活动轮次内调用")
        summary = arguments.get("summary")
        if arguments.keys() - {"summary"} or (summary is not None and not isinstance(summary, str)):
            raise CoreError("INVALID_ARGUMENT", "任务摘要须为文本")
        current, previous = replies
        return TurnCompletion(completion_text(current, summary, previous))

    return end_task
