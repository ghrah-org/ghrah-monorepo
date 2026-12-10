"""为受管工具准备持久问答或经审批的效果。"""

from collections.abc import Callable, Coroutine
from dataclasses import dataclass
from typing import Any

from ghrah.ability.access import AbilityAccess
from ghrah.ability.records import BoundTool
from ghrah.agents.ask import ASK, ASK_KIND, check_questions
from ghrah.agents.managed_tools import LogicalToolCall
from ghrah.agents.workspace_approval import APPROVAL_KINDS, approved_plan
from ghrah.communication.human_input import HumanInputs
from ghrah.communication.records import DeliveryClaim
from ghrah.errors import CoreError

type HumanInputPort = Callable[[], Coroutine[Any, Any, bool]]


@dataclass(frozen=True, slots=True)
class InputRequest:
    """待持久登记的用户输入及其请求内容。"""

    kind: str
    prompt: dict


async def prepare_input(
    claim: DeliveryClaim,
    tool: BoundTool,
    item: LogicalToolCall,
    check: HumanInputPort | None,
    waits: HumanInputs,
    abilities: AbilityAccess,
) -> InputRequest | dict | None:
    """复用已完成的问答，或为受信效果生成需要答复的精确计划。"""
    key = (claim.turn.turn_id, item.step, item.position)
    if tool.ref == ASK:
        result = waits.result(*key, kind=ASK_KIND)
        if result is not None:
            if "response" in result:
                result["answers"] = result.pop("response")
            return result
        await _require_room(claim, check)
        questions = item.call.arguments["questions"]
        check_questions(questions)
        return InputRequest(ASK_KIND, {"questions": questions})

    kind = APPROVAL_KINDS[tool.ref]
    decision = waits.decision(*key, kind=kind)
    plan_id = approved_plan(decision)[0] if decision is not None else None
    await _require_room(claim, check)
    planner = abilities.managed_planner(tool.ref)
    if planner is None:
        raise CoreError("TOOL_UNAVAILABLE", "Workspace 试算入口不可用")
    prompt = await planner(claim.run, item.call.arguments)
    if plan_id is None:
        return InputRequest(kind, prompt)
    if prompt["plan_id"] != plan_id:
        raise CoreError("WORKSPACE_PLAN_CHANGED", "Workspace 执行计划已改变")
    approved_plan(decision)
    return None


async def _require_room(claim: DeliveryClaim, check: HumanInputPort | None) -> None:
    if claim.turn.message.room is None or check is None or not await check():
        raise CoreError("HUMAN_INPUT_UNAVAILABLE", "该轮次没有 Room 答复入口")
