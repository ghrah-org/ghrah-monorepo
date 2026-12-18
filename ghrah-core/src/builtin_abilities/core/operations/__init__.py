"""装配 ghrah.core 0.1.0 已实现的成员处理器。"""

from legacy.ability.package.library import AbilityLibrary
from legacy.ability.records import ToolHandler, ToolRef
from legacy.core import Core

from builtin_abilities.core.operations import (
    branch_info as branch_info_operation,
)
from builtin_abilities.core.operations import (
    describe_tool as describe_tool_operation,
)
from builtin_abilities.core.operations import (
    end_task as end_task_operation,
)
from builtin_abilities.core.operations import (
    load_skill as load_skill_operation,
)
from builtin_abilities.core.operations import (
    search_tools as search_tools_operation,
)


def handlers(core: Core, library: AbilityLibrary) -> dict[ToolRef, ToolHandler]:
    """返回 ghrah.core 0.1.0 中已实现的成员处理器。"""
    return {
        ToolRef("ghrah.core", "0.1.0", "branch_info"): branch_info_operation.handler(core, library),
        ToolRef("ghrah.core", "0.1.0", "search_tools"): search_tools_operation.handler(
            core, library
        ),
        ToolRef("ghrah.core", "0.1.0", "describe_tool"): describe_tool_operation.handler(
            core, library
        ),
        ToolRef("ghrah.core", "0.1.0", "load_skill"): load_skill_operation.handler(core, library),
        ToolRef("ghrah.core", "0.1.0", "end_task"): end_task_operation.handler(core, library),
    }
