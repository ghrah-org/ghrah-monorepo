"""通用技能发现与按需读取。"""

from ghrah.builtin_abilities.core_managed_discovery.discovery import Discovery
from ghrah.legacy.ability.package.library import AbilityLibrary
from ghrah.legacy.ability.records import ToolHandler, ToolRef
from ghrah.legacy.ability.system_entries import SKILL_LOAD, SKILL_SEARCH
from ghrah.legacy.core import Core

from .operations import load_skill, search_skills


def handlers(core: Core, library: AbilityLibrary) -> dict[ToolRef, ToolHandler]:
    """构建技能发现处理器，脚本执行由受托宿主单独核权。"""
    discovery = Discovery(core, library)
    return {
        SKILL_LOAD: load_skill.handler(discovery),
        SKILL_SEARCH: search_skills.handler(discovery),
    }
