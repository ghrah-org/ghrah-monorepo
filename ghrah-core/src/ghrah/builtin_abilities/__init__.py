"""Core 随包附带的 Ability 清单与实现。"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from ghrah.legacy.ability.records import ToolHandler, ToolRef

if TYPE_CHECKING:
    from ghrah.legacy.ability.package.library import AbilityLibrary
    from ghrah.legacy.core import Core

BUILTIN_ROOT = Path(__file__).parent
"""内置 Ability 包根目录；每个子目录同时存放清单与实现代码。"""


def core_tools(core: Core, library: AbilityLibrary) -> dict[ToolRef, ToolHandler]:
    """装配包内置成员的处理器，返回精确成员引用到处理器的映射。"""
    from ghrah.builtin_abilities import core as core_package
    from ghrah.builtin_abilities import core_managed_discovery, core_payload, human_input, skill
    from ghrah.legacy.ability.system_entries import READ_PAYLOAD

    return {
        **core_package.handlers(core, library),
        **core_managed_discovery.handlers(core, library),
        **human_input.handlers(core, library),
        READ_PAYLOAD: core_payload.handler(core),
        **skill.handlers(core, library),
    }
