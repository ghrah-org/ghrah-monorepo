"""Subject 根据可用路由生成 Project Agent 浏览器入口许可。"""

from ghrah_core.project_runtime.manager_contract import (
    ABILITY_ACTIONS,
    ABILITY_LIST,
    ABILITY_WRITES,
    BRANCH_COMPACT,
    BRANCH_COMPACTION_STATUS,
    BRANCH_CONFIGURATION_ACTIONS,
    BRANCH_DIRECTORY,
    BRANCH_TRANSCRIPT,
    BRANCH_UPDATE,
    CHAIN_FORK,
    CHAIN_READS,
)

BRANCH_CREATE = "project_agent_branch_create"
EXECUTION_CONFIGURE = "project_agent_execution_configure"
TURN_ABORT = "project_agent_turn_abort"
TURN_RESUME = "project_agent_turn_resume"
TURN_ACTIONS = {
    "project_agent_turn_pause": "agent_turn_pause",
    TURN_RESUME: "agent_turn_resume",
    TURN_ABORT: "agent_turn_abort",
}
MANAGER_ACTIONS = (
    *CHAIN_READS,
    *ABILITY_ACTIONS,
    CHAIN_FORK,
    *BRANCH_CONFIGURATION_ACTIONS,
    BRANCH_UPDATE,
    *TURN_ACTIONS,
    EXECUTION_CONFIGURE,
    BRANCH_COMPACT,
    BRANCH_COMPACTION_STATUS,
)


def manager_browser_grants(enabled: bool, granted: set[str]) -> tuple[tuple[str, ...], dict]:
    """仅在取得完整读许可时发布面板和对应路由。"""
    reads = (BRANCH_DIRECTORY, BRANCH_TRANSCRIPT)
    branches = reads if enabled and set(reads) <= granted else ()
    chain = CHAIN_READS if branches and set(CHAIN_READS) <= granted else ()
    abilities = (ABILITY_LIST,) if enabled and ABILITY_LIST in granted else ()
    writable = bool(abilities) and set(ABILITY_WRITES) <= granted
    fork = (CHAIN_FORK,) if chain and CHAIN_FORK in granted else ()
    branch_configuration = (
        BRANCH_CONFIGURATION_ACTIONS
        if chain and set(BRANCH_CONFIGURATION_ACTIONS) <= granted
        else ()
    )
    branch_create = bool(chain) and BRANCH_CREATE in granted
    branch_update = bool(chain) and BRANCH_UPDATE in granted
    turns = TURN_ACTIONS if enabled and set(TURN_ACTIONS) <= granted else ()
    execution = enabled and EXECUTION_CONFIGURE in granted
    branch_compaction_read = bool(chain) and BRANCH_COMPACTION_STATUS in granted
    branch_compaction_write = branch_compaction_read and BRANCH_COMPACT in granted
    return (
        *chain,
        *fork,
        *((BRANCH_CREATE,) if branch_create else ()),
        *branches,
        *branch_configuration,
        *((BRANCH_UPDATE,) if branch_update else ()),
        *turns,
        *((EXECUTION_CONFIGURE,) if execution else ()),
        *((BRANCH_COMPACTION_STATUS,) if branch_compaction_read else ()),
        *((BRANCH_COMPACT,) if branch_compaction_write else ()),
        *abilities,
        *(ABILITY_WRITES if writable else ()),
    ), {
        "agent_branch_update": branch_update,
        "agent_branch_configuration": bool(branch_configuration),
        "agent_turn_control": bool(turns),
        "agent_execution_write": execution,
        "agent_branch_compaction_read": branch_compaction_read,
        "agent_branch_compaction_write": branch_compaction_write,
        "agent_context_write": branch_create,
        "agent_branch_fork": bool(fork),
        "agent_action_chain": bool(chain),
        "agent_branch_read": bool(branches),
        "agent_abilities": "write" if writable else "read" if abilities else None,
    }
