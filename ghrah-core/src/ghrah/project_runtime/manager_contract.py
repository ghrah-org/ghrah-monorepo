"""AgentManager 使用的 Project Agent 动作。"""

CHAIN_BRANCHES = "project_agent_chain_branches"
CHAIN_HISTORY = "project_agent_chain_history"
CHAIN_NODE = "project_agent_chain_node"
CHAIN_TOPOLOGY = "project_agent_chain_topology"
CHAIN_TURN = "project_agent_chain_turn"
CHAIN_READS = (CHAIN_BRANCHES, CHAIN_HISTORY, CHAIN_NODE, CHAIN_TOPOLOGY, CHAIN_TURN)

CHAIN_FORK = "project_agent_chain_fork"
BRANCH_DEFAULT = "project_agent_branch_default"
BRANCH_DIRECTORY = "project_agent_branch_directory"
BRANCH_TRANSCRIPT = "project_agent_branch_transcript"
BRANCH_UPDATE = "project_agent_branch_update"
BRANCH_CONFIGURATION = "project_agent_branch_configuration"
BRANCH_CONFIGURE = "project_agent_branch_configure"
BRANCH_CONFIGURATION_ACTIONS = (BRANCH_CONFIGURATION, BRANCH_CONFIGURE)
BRANCH_COMPACT = "project_agent_branch_compact"
BRANCH_COMPACTION_STATUS = "project_agent_branch_compaction_status"
TURN_ADMISSION = "project_agent_turn_admission"

ABILITY_LIST = "project_agent_ability_list"
ABILITY_BIND = "project_agent_ability_bind"
ABILITY_UPDATE_MEMBERS = "project_agent_ability_update_members"
ABILITY_WRITES = {
    "project_agent_ability_grant": "ability_grant",
    "project_agent_ability_revoke": "ability_revoke",
    ABILITY_UPDATE_MEMBERS: "ability_members_update",
    ABILITY_BIND: "ability_bind",
    "project_agent_ability_unbind": "ability_unbind",
}
ABILITY_ACTIONS = (ABILITY_LIST, *ABILITY_WRITES)
MANAGER_ACTIONS = (
    *CHAIN_READS,
    *ABILITY_ACTIONS,
    CHAIN_FORK,
    *BRANCH_CONFIGURATION_ACTIONS,
    BRANCH_UPDATE,
    BRANCH_COMPACT,
    BRANCH_COMPACTION_STATUS,
)

PROJECT_AGENT_ACTIONS = (
    "project_agent_model",
    "project_agent_usage",
    BRANCH_TRANSCRIPT,
    *MANAGER_ACTIONS,
    BRANCH_DEFAULT,
    BRANCH_DIRECTORY,
)
