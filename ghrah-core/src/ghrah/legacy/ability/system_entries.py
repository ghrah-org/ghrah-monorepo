"""由 Core 保留工具名并按精确授予声明的系统入口。"""

from ghrah.legacy.ability.records import BoundTool, ToolRef, ToolSpec
from ghrah.legacy.errors import CoreError

SEARCH_TOOLS, DESCRIBE_TOOL, SEARCH_SKILLS, LOAD_SKILL, EXECUTE_TOOL = (
    ToolRef("ghrah.core", "0.2.0", name)
    for name in ("search_tools", "describe_tool", "search_skills", "load_skill", "execute_tool")
)
DISCOVERY_ENTRIES = (SEARCH_TOOLS, DESCRIBE_TOOL, SEARCH_SKILLS, LOAD_SKILL, EXECUTE_TOOL)
RUN_SCRIPT = ToolRef("ghrah.core", "0.3.0", "run_script")
SKILL_SEARCH, SKILL_LOAD, SKILL_RUN = (
    ToolRef("ghrah.skill", "0.1.0", name) for name in ("search_skills", "load_skill", "run_script")
)
SKILL_ENTRIES = (SKILL_SEARCH, SKILL_LOAD, SKILL_RUN)
SKILL_LOADERS = (LOAD_SKILL, SKILL_LOAD)
SCRIPT_RUNNERS = (RUN_SCRIPT, SKILL_RUN)
BIND_MEMBER, UNBIND_MEMBER = (
    ToolRef("ghrah.core", "0.4.0", name) for name in ("bind_member", "unbind_member")
)
END_TASK = ToolRef("ghrah.core", "0.1.0", "end_task")
READ_PAYLOAD = ToolRef("ghrah.core", "0.5.0", "read_payload")
RECALL_CONTEXT = ToolRef("ghrah.core", "0.1.0", "recall_context")
CONFIGURATION_ACTIONS = (BIND_MEMBER, UNBIND_MEMBER)
TRANSACTIONAL_ACTIONS = (*CONFIGURATION_ACTIONS, END_TASK)
SYSTEM_ENTRIES = (*DISCOVERY_ENTRIES, RUN_SCRIPT, *CONFIGURATION_ACTIONS, *SKILL_ENTRIES)
_DEDICATED = {(ref.package, ref.member) for ref in SYSTEM_ENTRIES} | {
    ("ghrah.core", "conversation"),
    ("ghrah.core", "branch_info"),
    ("ghrah.core", "end_task"),
    ("ghrah.core", "recall_context"),
    (READ_PAYLOAD.package, READ_PAYLOAD.member),
    ("ghrah.human_input", "ask"),
    ("ghrah.project_message", "send"),
}


def system_binding(ref: ToolRef, spec: ToolSpec) -> BoundTool:
    """为系统入口生成稳定的声明标识，无需新增持久 Agent 别名。"""
    return BoundTool(_binding_id(ref), ref.member, ref, spec)


def is_system_binding(tool: BoundTool) -> bool:
    """核对声明身份属于 Core 保留的系统入口。"""
    return (
        tool.ref in SYSTEM_ENTRIES
        and tool.name == tool.ref.member
        and tool.binding_id == _binding_id(tool.ref)
    )


def generic_target(ref: ToolRef) -> bool:
    """判断精确成员可进入通用转调的候选集合。"""
    return (ref.package, ref.member) not in _DEDICATED


def exact_ref(value: object) -> ToolRef:
    """校验模型请求的版本化成员引用。"""
    if not isinstance(value, dict) or value.keys() != {"package", "version", "member"}:
        raise CoreError("INVALID_TOOL_ARGUMENTS", "需要包含包、版本、成员的精确引用")
    try:
        return ToolRef(value["package"], value["version"], value["member"])
    except CoreError as exc:
        raise CoreError("INVALID_TOOL_ARGUMENTS", "能力成员引用无效") from exc


def _binding_id(ref: ToolRef) -> str:
    if ref in SKILL_ENTRIES:
        return f"system-{ref.package}-{ref.member}-{ref.version}"
    return f"system-{ref.member}-{ref.version}"
