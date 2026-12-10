"""把账本中的模型调用解析为一个可执行目标及其授权前提。"""

from dataclasses import dataclass

from ghrah.ability.access import AbilityAccess
from ghrah.ability.records import BoundTool, JsonValue, ToolRef
from ghrah.ability.system_entries import EXECUTE_TOOL, LOAD_SKILL, exact_ref
from ghrah.agents.branch_tools import tool_effect
from ghrah.agents.managed_tools import LogicalToolCall, accepted_target, validate_arguments
from ghrah.communication.records import DeliveryClaim
from ghrah.errors import CoreError


@dataclass(frozen=True, slots=True)
class ManagedInvocation:
    """保留模型外层声明、真实目标与通过校验的宿主参数。"""

    declaration: BoundTool
    ref: ToolRef
    arguments: dict[str, JsonValue]
    skill: ToolRef | None = None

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
        if self.forwarded:
            policy = claim.tool_policy
            if policy is None or not any(
                target.ref == self.ref and target.effect == tool_effect(abilities, self.ref)
                for target in policy.on_demand_targets
            ):
                raise CoreError("ABILITY_DENIED", "真实目标的效果契约与领取范围不符")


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
    if ref in (EXECUTE_TOOL, LOAD_SKILL):
        exact_ref(arguments.get("ref"))
        accepted = item.target_ref
        if accepted is None or accepted != accepted_target(claim, declaration, item.call):
            raise CoreError("ABILITY_DENIED", "目标成员超出轮次授权范围")
        if ref == LOAD_SKILL:
            skill = accepted
        else:
            ref, arguments = accepted, arguments["arguments"]
            assert isinstance(arguments, dict)
    invocation = ManagedInvocation(declaration, ref, arguments, skill)
    invocation.authorize(abilities, claim)
    if invocation.forwarded:
        spec = abilities.catalog.tool_spec(ref)
        if spec is None:
            raise CoreError("TOOL_UNAVAILABLE", "按需调用目标的定义不可用")
        validate_arguments(
            BoundTool(declaration.binding_id, declaration.name, ref, spec), arguments
        )
    return invocation
