"""为受管工具准备持久问答或经审批的效果。"""

from collections.abc import Callable, Coroutine
from dataclasses import dataclass
from typing import Any

from ghrah.ability.access import AbilityAccess
from ghrah.ability.records import ToolRef
from ghrah.ability.requests import OPERATION_REQUEST
from ghrah.agents.ask import ASK, ASK_KIND, check_questions
from ghrah.agents.managed_effects import ManagedCallAddress
from ghrah.agents.managed_tools import LogicalToolCall
from ghrah.agents.tool_approval import DirectPlan, ExecutionPlan, approved_plan
from ghrah.agents.tool_invocation import ManagedInvocation
from ghrah.communication.human_input import HumanInputs
from ghrah.communication.records import DeliveryClaim
from ghrah.errors import CoreError

type HumanInputPort = Callable[[str], Coroutine[Any, Any, bool]]


@dataclass(frozen=True, slots=True)
class InputRequest:
    """待持久登记的用户输入及其请求内容。"""

    kind: str
    prompt: dict


def needs_input(ref: ToolRef, abilities: AbilityAccess) -> bool:
    """判断该受管工具是否须先取得人类输入。"""
    return ref == ASK or abilities.component_tools.requires_plan(ref)


async def prepare_input(
    claim: DeliveryClaim,
    invocation: ManagedInvocation,
    item: LogicalToolCall,
    check: HumanInputPort | None,
    waits: HumanInputs,
    abilities: AbilityAccess,
    authorize: Callable[[], None],
) -> InputRequest | dict | ExecutionPlan:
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

    registry = abilities.registry
    request_kind = registry.request_kind(invocation.ref)
    kind = request_kind or registry.approval_kind(invocation.ref)
    assert kind is not None
    decision = waits.decision(*key, kind=kind)
    # 先处理持久答复，拒绝或过期不能被重新试算时的直接放行覆盖。
    approval = approved_plan(decision) if decision is not None else None
    if not request_kind:
        await _require_channel(check, kind)
    authorize()
    address = ManagedCallAddress.claimed(
        claim, item.step, item.position, invocation.declaration.binding_id
    )
    prompt = await registry.plan(invocation.ref, address, invocation.arguments)
    if request_kind:
        ruling = prompt
        changed = (
            "OPERATION_PLAN_CHANGED" if kind == OPERATION_REQUEST else "WORKSPACE_PLAN_CHANGED"
        )
        if ruling["decision"] == "ALLOW":
            if approval is not None:
                raise CoreError(changed, "等待期间执行策略已变化")
            return DirectPlan(ruling["plan_id"])
        if not ruling["requestable"] or not invocation.request_reason:
            return {
                "error": "ACCESS_DENIED",
                "effect": "none",
                "reason": ruling["reason"],
                "requestable": ruling["requestable"],
            }
        prompt = {
            **ruling["plan"],
            "reason": ruling["reason"],
            "request_reason": invocation.request_reason,
        }
        if approval is None:
            authorize()
            await _require_channel(check, kind)
        elif prompt != decision["prompt"]:
            raise CoreError(changed, "申请计划已变化")
    if approval is None:
        return InputRequest(kind, prompt)
    if prompt["plan_id"] != approval.plan_id:
        raise CoreError("WORKSPACE_PLAN_CHANGED", "工具执行计划已改变")
    return approved_plan(decision)


async def _require_channel(check: HumanInputPort | None, kind: str) -> None:
    if check is None or not await check(kind):
        raise CoreError("HUMAN_INPUT_UNAVAILABLE", "该轮次没有可用的人类输入渠道")
