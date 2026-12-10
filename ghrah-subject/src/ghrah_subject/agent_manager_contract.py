"""AgentManager 使用的 Project Agent 动作。"""

CHAIN_BRANCHES = "project_agent_chain_branches"
CHAIN_HISTORY = "project_agent_chain_history"
CHAIN_NODE = "project_agent_chain_node"
CHAIN_READS = (CHAIN_BRANCHES, CHAIN_HISTORY, CHAIN_NODE)

CONTEXT_CREATE = "project_agent_context_create"
CONTEXT_COMPACT = "project_agent_context_compact"
CONTEXT_STATUS = "project_agent_context_status"
CHAIN_FORK = "project_agent_chain_fork"
BRANCH_CONFIGURATION = "project_agent_branch_configuration"
BRANCH_CONFIGURE = "project_agent_branch_configure"
BRANCH_CONFIGURATION_ACTIONS = (BRANCH_CONFIGURATION, BRANCH_CONFIGURE)
BRANCH_COMPACT = "project_agent_branch_compact"
BRANCH_COMPACTION_STATUS = "project_agent_branch_compaction_status"
EXECUTION_CONFIGURE = "project_agent_execution_configure"
TURN_PAUSE = "project_agent_turn_pause"
TURN_RESUME = "project_agent_turn_resume"
TURN_ABORT = "project_agent_turn_abort"
TURN_ACTIONS = (TURN_PAUSE, TURN_RESUME, TURN_ABORT)
TURN_ADMISSION = "project_agent_turn_admission"
CONTEXT_WRITES = (CONTEXT_CREATE, CONTEXT_COMPACT, CHAIN_FORK)
CONTEXT_ACTIONS = (*CONTEXT_WRITES, CONTEXT_STATUS)

ABILITY_LIST = "project_agent_ability_list"
ABILITY_BIND = "project_agent_ability_bind"
ABILITY_WRITES = {
    "project_agent_ability_grant": "ability_grant",
    "project_agent_ability_revoke": "ability_revoke",
    ABILITY_BIND: "ability_bind",
    "project_agent_ability_unbind": "ability_unbind",
}
ABILITY_ACTIONS = (ABILITY_LIST, *ABILITY_WRITES)
MANAGER_ACTIONS = (
    *CHAIN_READS,
    *ABILITY_ACTIONS,
    *CONTEXT_ACTIONS,
    *BRANCH_CONFIGURATION_ACTIONS,
    *TURN_ACTIONS,
    EXECUTION_CONFIGURE,
    BRANCH_COMPACT,
    BRANCH_COMPACTION_STATUS,
)


def manager_browser_grants(
    enabled: bool, granted: set[str], sessions_enabled: bool = False
) -> tuple[tuple[str, ...], dict]:
    """仅在取得完整读许可时发布面板和对应路由。"""
    chain = CHAIN_READS if enabled and set(CHAIN_READS) <= granted else ()
    abilities = (ABILITY_LIST,) if enabled and ABILITY_LIST in granted else ()
    writable = bool(abilities) and set(ABILITY_WRITES) <= granted
    contexts = (
        CONTEXT_ACTIONS if chain and sessions_enabled and set(CONTEXT_ACTIONS) <= granted else ()
    )
    branch_configuration = (
        BRANCH_CONFIGURATION_ACTIONS
        if chain and sessions_enabled and set(BRANCH_CONFIGURATION_ACTIONS) <= granted
        else ()
    )
    turns = TURN_ACTIONS if enabled and set(TURN_ACTIONS) <= granted else ()
    execution = enabled and EXECUTION_CONFIGURE in granted
    branch_compaction_read = (
        bool(chain) and sessions_enabled and BRANCH_COMPACTION_STATUS in granted
    )
    branch_compaction_write = branch_compaction_read and BRANCH_COMPACT in granted
    return (
        *chain,
        *contexts,
        *branch_configuration,
        *turns,
        *((EXECUTION_CONFIGURE,) if execution else ()),
        *((BRANCH_COMPACTION_STATUS,) if branch_compaction_read else ()),
        *((BRANCH_COMPACT,) if branch_compaction_write else ()),
        *abilities,
        *(ABILITY_WRITES if writable else ()),
    ), {
        "agent_branch_configuration": bool(branch_configuration),
        "agent_turn_control": bool(turns),
        "agent_execution_write": execution,
        "agent_branch_compaction_read": branch_compaction_read,
        "agent_branch_compaction_write": branch_compaction_write,
        "agent_context_write": bool(contexts),
        "agent_action_chain": bool(chain),
        "agent_abilities": "write" if writable else "read" if abilities else None,
    }
