"""装配 ghrah.human_input 0.1.0 的成员处理器。"""

from ghrah.builtin_abilities.human_input.operations import ask as ask_operation
from ghrah.legacy.ability.package.library import AbilityLibrary
from ghrah.legacy.ability.records import ToolHandler, ToolRef
from ghrah.legacy.agents.service.ask import ASK
from ghrah.legacy.core import Core


def handlers(core: Core, library: AbilityLibrary) -> dict[ToolRef, ToolHandler]:
    """返回 ghrah.human_input 0.1.0 的成员处理器。"""
    return {ASK: ask_operation.handler(core, library)}
