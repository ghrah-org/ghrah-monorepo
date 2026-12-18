"""在原逻辑调用事务内更新 Agent 默认工具。"""

from ghrah_core.legacy.ability.access import AbilityAccess
from ghrah_core.legacy.ability.records import JsonValue
from ghrah_core.legacy.ability.system_entries import BIND_MEMBER, exact_ref
from ghrah_core.legacy.agents.entity.managed_tools import LogicalToolCall
from ghrah_core.legacy.agents.entity.tool_invocation import ManagedInvocation
from ghrah_core.legacy.agents.service.tool_invocation import authorize_invocation
from ghrah_core.legacy.communication.records import DeliveryClaim
from ghrah_core.legacy.errors import CoreError


def update_default_tools(
    abilities: AbilityAccess,
    claim: DeliveryClaim,
    item: LogicalToolCall,
    invocation: ManagedInvocation,
) -> JsonValue:
    """按专用动作授权和账本目标更新继承分支的默认绑定。"""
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
    if invocation.ref == BIND_MEMBER:
        before = abilities.binding_snapshot(agent)["version"]
        abilities.bind_in_transaction(agent, name, ref, managed=True)
        changed = abilities.binding_snapshot(agent)["version"] != before
    else:
        changed = abilities.clear_default(agent, name, ref)
    return {"name": name, "changed": changed}
