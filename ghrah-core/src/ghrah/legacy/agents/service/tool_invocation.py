"""把账本中的模型调用解析为一个可执行目标及其授权前提。"""

from collections.abc import Callable

from ghrah.legacy.ability.access import AbilityAccess
from ghrah.legacy.ability.records import BoundTool, JsonValue
from ghrah.legacy.ability.requests import separate_reason
from ghrah.legacy.ability.system_entries import (
    EXECUTE_TOOL,
    SCRIPT_RUNNERS,
    SKILL_LOADERS,
    exact_ref,
)
from ghrah.legacy.agents.entity.managed_effects import ManagedCallAddress
from ghrah.legacy.agents.entity.managed_tools import LogicalToolCall
from ghrah.legacy.agents.entity.termination import TurnCompletion
from ghrah.legacy.agents.entity.tool_approval import ExecutionPlan
from ghrah.legacy.agents.entity.tool_invocation import ManagedInvocation
from ghrah.legacy.agents.service.branch_tools import tool_effect
from ghrah.legacy.agents.service.managed_tools import accepted_target, validate_arguments
from ghrah.legacy.communication.records import DeliveryClaim
from ghrah.legacy.errors import CoreError


def resolve_invocation(
    abilities: AbilityAccess, claim: DeliveryClaim, item: LogicalToolCall
) -> ManagedInvocation:
    """按原声明和账本目标恢复调用，并验证实际目标的参数。"""
    policy = claim.tool_policy
    declaration = (
        next((tool for tool in policy.managed if tool.name == item.call.name), None)
        if policy
        else None
    )
    if declaration is None or declaration.binding_id != item.binding_id:
        raise CoreError("ABILITY_DENIED", "工具不在轮次领取范围内")
    validate_arguments(declaration, item.call.arguments)
    ref, arguments, skill = declaration.ref, item.call.arguments, None
    if ref in SCRIPT_RUNNERS and not abilities.trusted_managed(ref):
        authorize_invocation(ManagedInvocation(declaration, ref, arguments), abilities, claim)
    if ref in (EXECUTE_TOOL, *SKILL_LOADERS, *SCRIPT_RUNNERS):
        exact_ref(arguments.get("ref"))
        accepted = item.target_ref
        if accepted is None or accepted != accepted_target(claim, declaration, item.call):
            raise CoreError("ABILITY_DENIED", "目标成员超出轮次授权范围")
        if ref in (*SKILL_LOADERS, *SCRIPT_RUNNERS):
            skill = accepted
        else:
            ref, arguments = accepted, arguments["arguments"]
            assert isinstance(arguments, dict)
    reason = None
    request_kind = abilities.registry.request_kind(ref)
    if request_kind:
        arguments, reason = separate_reason(arguments)
    invocation = ManagedInvocation(declaration, ref, arguments, skill, reason)
    authorize_invocation(invocation, abilities, claim)
    if invocation.forwarded or request_kind:
        spec = abilities.catalog.tool_spec(ref)
        if spec is None:
            raise CoreError("TOOL_UNAVAILABLE", "按需调用目标的定义不可用")
        validate_arguments(
            BoundTool(declaration.binding_id, declaration.name, ref, spec), arguments
        )
    return invocation


def authorize_invocation(
    invocation: ManagedInvocation, abilities: AbilityAccess, claim: DeliveryClaim
) -> None:
    """在规划、续审和发出执行前复核外层声明及目标授权。"""
    agent_id = claim.run.agent_id
    if not abilities.binding_current(agent_id, invocation.declaration, managed=True):
        raise CoreError("ABILITY_DENIED", "工具绑定或入口授权已失效")
    if (invocation.forwarded or invocation.skill) and not abilities.explain(
        agent_id, invocation.skill or invocation.ref
    ).allowed:
        raise CoreError("ABILITY_DENIED", "目标成员未获授权")
    if not abilities.trusted_managed(invocation.ref):
        raise CoreError("TOOL_UNAVAILABLE", "受管工具的执行入口不可用")
    if invocation.ref in SCRIPT_RUNNERS and invocation.skill is not None:
        if invocation.arguments["script"] not in abilities.skill_scripts(invocation.skill):
            raise CoreError("ABILITY_DENIED", "Skill 脚本执行许可已失效")
    if invocation.forwarded:
        policy = claim.tool_policy
        if policy is None or not any(
            target.ref == invocation.ref and target.effect == tool_effect(abilities, invocation.ref)
            for target in policy.on_demand_targets
        ):
            raise CoreError("ABILITY_DENIED", "真实目标的效果契约与领取范围不符")


async def execute_invocation(
    invocation: ManagedInvocation,
    abilities: AbilityAccess,
    claim: DeliveryClaim,
    address: ManagedCallAddress,
    approval: ExecutionPlan | None,
    call_id: str,
    authorize: Callable[[], None],
) -> JsonValue | TurnCompletion:
    """由同一调用地址派发直接或按需请求。"""
    if invocation.forwarded:
        return await abilities.execute_on_demand(
            claim.run,
            invocation.ref,
            invocation.arguments,
            address=address,
            approval=approval,
            authorize_call=authorize,
            tool_call_id=call_id,
        )
    return await abilities.execute(
        claim.run,
        invocation.declaration,
        invocation.arguments,
        managed=True,
        address=address,
        approval=approval,
        check_claim=authorize,
        tool_call_id=call_id,
    )
