"""bind_member 与 unbind_member 共享的授权和目标校验。"""

from ghrah.legacy.ability.access import AbilityAccess
from ghrah.legacy.ability.records import ToolRef
from ghrah.legacy.ability.system_entries import exact_ref
from ghrah.legacy.agents.entity.managed_tools import LogicalToolCall
from ghrah.legacy.agents.entity.tool_invocation import ManagedInvocation
from ghrah.legacy.agents.service.tool_invocation import authorize_invocation
from ghrah.legacy.communication.records import DeliveryClaim
from ghrah.legacy.errors import CoreError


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
