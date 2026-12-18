"""bind_member 与 unbind_member 共享的授权和目标校验。"""

from legacy.ability.access import AbilityAccess
from legacy.ability.records import ToolRef
from legacy.ability.system_entries import exact_ref
from legacy.agents.entity.managed_tools import LogicalToolCall
from legacy.agents.entity.tool_invocation import ManagedInvocation
from legacy.agents.service.tool_invocation import authorize_invocation
from legacy.communication.records import DeliveryClaim
from legacy.errors import CoreError


def authorized_target(
    abilities: AbilityAccess,
    claim: DeliveryClaim,
    item: LogicalToolCall,
    invocation: ManagedInvocation,
) -> tuple[str, str, ToolRef]:
    """授权专用动作并校验账本目标与实时授予，返回 Agent、名称和引用。"""
    authorize_invocation(invocation, abilities, claim)
    ref = exact_ref(invocation.arguments.get("ref"))
    agent = claim.run.agent_id
    if (
        ref != item.target_ref
        or not abilities.catalog.has_member(ref)
        or not abilities.explain(agent, ref).allowed
    ):
        raise CoreError("ABILITY_DENIED", "Agent 尚未获授目标成员")
    name = invocation.arguments.get("name", ref.member)
    assert isinstance(name, str)
    return agent, name, ref
