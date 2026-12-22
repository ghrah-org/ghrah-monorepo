"""按技能包自身的授权入口调用发现服务。"""

from functools import partial

from ghrah.builtin_abilities.core_managed_discovery.discovery import Discovery
from ghrah.legacy.ability.records import ToolHandler
from ghrah.legacy.ability.system_entries import SKILL_LOAD


def handler(discovery: Discovery) -> ToolHandler:
    """固定技能包的精确入口，沿用当前轮次的授权检查。"""
    return partial(discovery.load_skill, entry=SKILL_LOAD)
