"""AgentManager 使用的 Project Agent 动作。"""

CHAIN_BRANCHES = "project_agent_chain_branches"
CHAIN_HISTORY = "project_agent_chain_history"
CHAIN_NODE = "project_agent_chain_node"
CHAIN_READS = (CHAIN_BRANCHES, CHAIN_HISTORY, CHAIN_NODE)

CONTEXT_CREATE = "project_agent_context_create"
CONTEXT_COMPACT = "project_agent_context_compact"
CONTEXT_STATUS = "project_agent_context_status"
CHAIN_FORK = "project_agent_chain_fork"
BRANCH_CREATE = "project_agent_branch_create"
BRANCH_DEFAULT = "project_agent_branch_default"
BRANCH_DIRECTORY = "project_agent_branch_directory"
BRANCH_LIFECYCLE_ACTIONS = (BRANCH_CREATE, BRANCH_DEFAULT, BRANCH_DIRECTORY)
BRANCH_UPDATE = "project_agent_branch_update"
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
    BRANCH_UPDATE,
    *TURN_ACTIONS,
    EXECUTION_CONFIGURE,
    BRANCH_COMPACT,
    BRANCH_COMPACTION_STATUS,
)
