"""把账本中的模型调用解析为一个可执行目标及其授权前提。"""

from collections.abc import Callable
from dataclasses import dataclass

from ghrah.ability.access import AbilityAccess
from ghrah.ability.records import BoundTool, JsonValue, ToolRef
from ghrah.ability.requests import separate_reason
from ghrah.ability.system_entries import EXECUTE_TOOL, SCRIPT_RUNNERS, SKILL_LOADERS, exact_ref
from ghrah.agents.branch_tools import tool_effect
from ghrah.agents.managed_effects import ManagedCallAddress
from ghrah.agents.managed_tools import LogicalToolCall, accepted_target, validate_arguments
from ghrah.agents.termination import TurnCompletion
from ghrah.agents.tool_approval import ExecutionPlan
from ghrah.communication.records import DeliveryClaim
from ghrah.errors import CoreError


@dataclass(frozen=True, slots=True)
class ManagedInvocation:
    """保留模型外层声明、真实目标与通过校验的宿主参数。"""

    declaration: BoundTool
    ref: ToolRef
    arguments: dict[str, JsonValue]
    skill: ToolRef | None = None
    request_reason: str | None = None

    @property
    def forwarded(self) -> bool:
        """检查是否经按需调用入口转发到另一个 Operation。"""
        return self.declaration.ref == EXECUTE_TOOL

    def authorize(self, abilities: AbilityAccess, claim: DeliveryClaim) -> None:
        """在规划、续审和发出执行前复核外层声明及目标授权。"""
        agent_id = claim.run.agent_id
        if not abilities.binding_current(agent_id, self.declaration, managed=True):
            raise CoreError("ABILITY_DENIED", "工具绑定或入口授权已失效")
        if (self.forwarded or self.skill) and not abilities.explain(
            agent_id, self.skill or self.ref
        ).allowed:
            raise CoreError("ABILITY_DENIED", "目标成员未获授权")
        if not abilities.trusted_managed(self.ref):
            raise CoreError("TOOL_UNAVAILABLE", "受管工具的执行入口不可用")
        if self.ref in SCRIPT_RUNNERS and self.skill is not None:
            if self.arguments["script"] not in abilities.skill_scripts(self.skill):
                raise CoreError("ABILITY_DENIED", "Skill 脚本执行许可已失效")
        if self.forwarded:
            policy = claim.tool_policy
            if policy is None or not any(
                target.ref == self.ref and target.effect == tool_effect(abilities, self.ref)
                for target in policy.on_demand_targets
            ):
                raise CoreError("ABILITY_DENIED", "真实目标的效果契约与领取范围不符")

    async def execute(
        self,
        abilities: AbilityAccess,
        claim: DeliveryClaim,
        address: ManagedCallAddress,
        approval: ExecutionPlan | None,
        call_id: str,
        authorize: Callable[[], None],
    ) -> JsonValue | TurnCompletion:
        """由同一调用地址派发直接或按需请求。"""
        if self.forwarded:
            return await abilities.execute_on_demand(
                claim.run,
                self.ref,
                self.arguments,
                address=address,
                approval=approval,
                authorize_call=authorize,
                tool_call_id=call_id,
            )
        return await abilities.execute(
            claim.run,
            self.declaration,
            self.arguments,
            managed=True,
            address=address,
            approval=approval,
            check_claim=authorize,
            tool_call_id=call_id,
        )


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
        ManagedInvocation(declaration, ref, arguments).authorize(abilities, claim)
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
    invocation.authorize(abilities, claim)
    if invocation.forwarded or request_kind:
        spec = abilities.catalog.tool_spec(ref)
        if spec is None:
            raise CoreError("TOOL_UNAVAILABLE", "按需调用目标的定义不可用")
        validate_arguments(
            BoundTool(declaration.binding_id, declaration.name, ref, spec), arguments
        )
    return invocation
