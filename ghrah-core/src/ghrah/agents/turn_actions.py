"""在原逻辑调用事务内更新 Agent 默认工具。"""

from ghrah.ability.access import AbilityAccess
from ghrah.ability.records import JsonValue
from ghrah.ability.system_entries import BIND_MEMBER, exact_ref
from ghrah.agents.managed_tools import LogicalToolCall
from ghrah.agents.tool_invocation import ManagedInvocation
from ghrah.communication.records import DeliveryClaim
from ghrah.errors import CoreError


def update_default_tools(
    abilities: AbilityAccess,
    claim: DeliveryClaim,
    item: LogicalToolCall,
    invocation: ManagedInvocation,
) -> JsonValue:
    """按专用动作授权和账本目标更新继承分支的默认绑定。"""
    invocation.authorize(abilities, claim)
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
