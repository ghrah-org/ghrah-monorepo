"""为受管工具准备持久问答或经审批的效果。"""

from collections.abc import Callable

from ghrah_core.legacy.ability.access import AbilityAccess
from ghrah_core.legacy.ability.records import ToolRef
from ghrah_core.legacy.agents.entity.managed_effects import ManagedCallAddress
from ghrah_core.legacy.agents.entity.managed_tools import LogicalToolCall
from ghrah_core.legacy.agents.entity.tool_approval import ApprovedPlan
from ghrah_core.legacy.agents.entity.tool_invocation import ManagedInvocation
from ghrah_core.legacy.agents.service.ask import (
    ASK,
    ASK_KIND,
    check_questions,
)
from ghrah_core.legacy.agents.service.tool_approval import approved_plan
from ghrah_core.legacy.communication.human_input import HumanInputs
from ghrah_core.legacy.communication.records import DeliveryClaim
from ghrah_core.legacy.errors import CoreError

from ..entity.managed_input import HumanInputPort, InputRequest


def needs_input(ref: ToolRef, abilities: AbilityAccess) -> bool:
    """判断该受管工具是否须先取得人类输入。"""
    return ref == ASK or abilities.component_tools.approval_kind(ref) is not None


async def prepare_input(
    claim: DeliveryClaim,
    invocation: ManagedInvocation,
    item: LogicalToolCall,
    check: HumanInputPort | None,
    waits: HumanInputs,
    abilities: AbilityAccess,
    authorize: Callable[[], None],
) -> InputRequest | dict | ApprovedPlan:
    """复用已完成的问答，或为受信效果生成需要答复的精确计划。"""
    key = (claim.turn.turn_id, item.step, item.position)
    if invocation.ref == ASK:
        result = waits.result(*key, kind=ASK_KIND)
        if result is not None:
            if "response" in result:
                result["answers"] = result.pop("response")
            return result
        await _require_channel(check, ASK_KIND)
        authorize()
        questions = invocation.arguments["questions"]
        check_questions(questions)
        return InputRequest(ASK_KIND, {"questions": questions})

    kind = abilities.component_tools.approval_kind(invocation.ref)
    assert kind is not None
    decision = waits.decision(*key, kind=kind)
    approval = approved_plan(decision) if decision is not None else None
    await _require_channel(check, kind)
    authorize()
    address = ManagedCallAddress.claimed(
        claim, item.step, item.position, invocation.declaration.binding_id
    )
    prompt = await abilities.component_tools.plan(invocation.ref, address, invocation.arguments)
    if approval is None:
        return InputRequest(kind, prompt)
    if prompt["plan_id"] != approval.plan_id:
        raise CoreError("WORKSPACE_PLAN_CHANGED", "工具执行计划已改变")
    return approved_plan(decision)


async def _require_channel(check: HumanInputPort | None, kind: str) -> None:
    if check is None or not await check(kind):
        raise CoreError("HUMAN_INPUT_UNAVAILABLE", "该轮次没有可用的人类输入渠道")
