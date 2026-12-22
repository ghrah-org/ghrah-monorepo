"""ghrah.core 0.4.0 的 bind_member 成员。"""

from ghrah.builtin_abilities.core_turn_actions.operations._shared import authorized_target
from ghrah.legacy.ability.access import AbilityAccess
from ghrah.legacy.ability.records import JsonValue
from ghrah.legacy.agents.entity.managed_tools import LogicalToolCall
from ghrah.legacy.agents.entity.tool_invocation import ManagedInvocation
from ghrah.legacy.communication.records import DeliveryClaim


def bind_member(
    abilities: AbilityAccess,
    claim: DeliveryClaim,
    item: LogicalToolCall,
    invocation: ManagedInvocation,
) -> JsonValue:
    """在当前逻辑调用事务内把目标成员设为继承分支的默认工具。"""
    agent, name, ref = authorized_target(abilities, claim, item, invocation)
    before = abilities.binding_snapshot(agent)["version"]
    abilities.bind_in_transaction(agent, name, ref, managed=True)
    changed = abilities.binding_snapshot(agent)["version"] != before
    return {"name": name, "changed": changed}
