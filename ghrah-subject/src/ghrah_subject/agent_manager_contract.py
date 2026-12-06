"""AgentManager 使用的 Project Agent 动作。"""

CHAIN_BRANCHES = "project_agent_chain_branches"
CHAIN_HISTORY = "project_agent_chain_history"
CHAIN_NODE = "project_agent_chain_node"
CHAIN_READS = (CHAIN_BRANCHES, CHAIN_HISTORY, CHAIN_NODE)

ABILITY_LIST = "project_agent_ability_list"
ABILITY_WRITES = {
    "project_agent_ability_grant": "ability_grant",
    "project_agent_ability_revoke": "ability_revoke",
    "project_agent_ability_bind": "ability_bind",
    "project_agent_ability_unbind": "ability_unbind",
}
ABILITY_ACTIONS = (ABILITY_LIST, *ABILITY_WRITES)
MANAGER_ACTIONS = (*CHAIN_READS, *ABILITY_ACTIONS)


def manager_browser_grants(enabled: bool, granted: set[str]) -> tuple[tuple[str, ...], dict]:
    """仅在取得完整读许可时发布面板和对应路由。"""
    chain = CHAIN_READS if enabled and set(CHAIN_READS) <= granted else ()
    abilities = (ABILITY_LIST,) if enabled and ABILITY_LIST in granted else ()
    writable = bool(abilities) and set(ABILITY_WRITES) <= granted
    return (*chain, *abilities, *(ABILITY_WRITES if writable else ())), {
        "agent_action_chain": bool(chain),
        "agent_abilities": "write" if writable else "read" if abilities else None,
    }
