"""装配 ghrah.core 0.2.0 的受管发现成员处理器。"""

from ghrah.builtin_abilities.core_managed_discovery.operations import (
    describe_tool as describe_tool_operation,
)
from ghrah.builtin_abilities.core_managed_discovery.operations import (
    execute_tool as execute_tool_operation,
)
from ghrah.builtin_abilities.core_managed_discovery.operations import (
    load_skill as load_skill_operation,
)
from ghrah.builtin_abilities.core_managed_discovery.operations import (
    search_skills as search_skills_operation,
)
from ghrah.builtin_abilities.core_managed_discovery.operations import (
    search_tools as search_tools_operation,
)
from ghrah.legacy.ability.package.library import AbilityLibrary
from ghrah.legacy.ability.records import ToolHandler, ToolRef
from ghrah.legacy.core import Core


def handlers(core: Core, library: AbilityLibrary) -> dict[ToolRef, ToolHandler]:
    """返回 ghrah.core 0.2.0 的受管发现处理器。"""
    return {
        ToolRef("ghrah.core", "0.2.0", "search_tools"): search_tools_operation.handler(
            core, library
        ),
        ToolRef("ghrah.core", "0.2.0", "describe_tool"): describe_tool_operation.handler(
            core, library
        ),
        ToolRef("ghrah.core", "0.2.0", "search_skills"): search_skills_operation.handler(
            core, library
        ),
        ToolRef("ghrah.core", "0.2.0", "load_skill"): load_skill_operation.handler(core, library),
        ToolRef("ghrah.core", "0.2.0", "execute_tool"): execute_tool_operation.handler(
            core, library
        ),
    }
