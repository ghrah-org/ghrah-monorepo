"""轮次内派生所需的可见模型回执与历史快照。"""

BRANCH_FORK_SCHEMA = (
    """
    CREATE TABLE action_model_replies (
        node_id TEXT PRIMARY KEY REFERENCES action_chain_nodes(node_id),
        text TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE action_fork_history (
        branch_id TEXT NOT NULL REFERENCES action_chain_branches(branch_id),
        node_id TEXT NOT NULL REFERENCES action_chain_nodes(node_id),
        history TEXT NOT NULL,
        PRIMARY KEY (branch_id, node_id)
    )
    """,
)
