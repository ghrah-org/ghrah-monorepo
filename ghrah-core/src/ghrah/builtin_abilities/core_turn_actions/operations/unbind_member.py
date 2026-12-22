"""ghrah.core 0.4.0 的 unbind_member 成员。"""

from ghrah.builtin_abilities.core_turn_actions.operations._shared import authorized_target
from ghrah.legacy.ability.access import AbilityAccess
from ghrah.legacy.ability.records import JsonValue
from ghrah.legacy.agents.entity.managed_tools import LogicalToolCall
from ghrah.legacy.agents.entity.tool_invocation import ManagedInvocation
from ghrah.legacy.communication.records import DeliveryClaim


def unbind_member(
    abilities: AbilityAccess,
    claim: DeliveryClaim,
    item: LogicalToolCall,
    invocation: ManagedInvocation,
) -> JsonValue:
    """在当前逻辑调用事务内清除继承分支的默认工具绑定。"""
    agent, name, ref = authorized_target(abilities, claim, item, invocation)
    changed = abilities.clear_default(agent, name, ref)
    return {"name": name, "changed": changed}
