"""ghrah.core 0.4.0 的默认工具动作实现。"""

from ghrah.builtin_abilities.core_turn_actions.operations.bind_member import bind_member
from ghrah.builtin_abilities.core_turn_actions.operations.unbind_member import unbind_member
from ghrah.legacy.ability.access import AbilityAccess
from ghrah.legacy.ability.records import JsonValue
from ghrah.legacy.ability.system_entries import BIND_MEMBER
from ghrah.legacy.agents.entity.managed_tools import LogicalToolCall
from ghrah.legacy.agents.entity.tool_invocation import ManagedInvocation
from ghrah.legacy.communication.records import DeliveryClaim

__all__ = ["update_default_tools"]


def update_default_tools(
    abilities: AbilityAccess,
    claim: DeliveryClaim,
    item: LogicalToolCall,
    invocation: ManagedInvocation,
) -> JsonValue:
    """按专用动作授权和账本目标分派默认绑定更新。"""
    handler = bind_member if invocation.ref == BIND_MEMBER else unbind_member
    return handler(abilities, claim, item, invocation)
