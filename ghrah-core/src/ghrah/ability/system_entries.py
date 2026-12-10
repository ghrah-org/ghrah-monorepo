"""由 Core 保留工具名并按精确授予声明的系统入口。"""

from ghrah.ability.records import BoundTool, ToolRef, ToolSpec

SEARCH_TOOLS, DESCRIBE_TOOL, SEARCH_SKILLS, LOAD_SKILL, EXECUTE_TOOL = (
    ToolRef("ghrah.core", "0.1.0", name)
    for name in ("search_tools", "describe_tool", "search_skills", "load_skill", "execute_tool")
)
DISCOVERY_ENTRIES = (SEARCH_TOOLS, DESCRIBE_TOOL, SEARCH_SKILLS, LOAD_SKILL, EXECUTE_TOOL)
_DEDICATED = {
    ("ghrah.core", name)
    for name in (
        "conversation",
        "session_info",
        "bind_member",
        "unbind_member",
        "end_task",
        "run_script",
    )
} | {("ghrah.human_input", "ask"), ("ghrah.project_message", "send")}


def system_binding(ref: ToolRef, spec: ToolSpec) -> BoundTool:
    """为系统入口生成稳定的声明标识，无需新增持久 Agent 别名。"""
    return BoundTool(_binding_id(ref), ref.member, ref, spec)


def is_system_binding(tool: BoundTool) -> bool:
    """核对声明身份属于 Core 保留的系统入口。"""
    return (
        tool.ref in DISCOVERY_ENTRIES
        and tool.name == tool.ref.member
        and tool.binding_id == _binding_id(tool.ref)
    )


def generic_target(ref: ToolRef) -> bool:
    """判断精确成员可进入通用转调的候选集合。"""
    return ref not in DISCOVERY_ENTRIES and (ref.package, ref.member) not in _DEDICATED


def _binding_id(ref: ToolRef) -> str:
    return f"system-{ref.member}-{ref.version}"
