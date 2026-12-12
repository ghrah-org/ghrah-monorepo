"""轮次内派生所需的可见模型回执与历史快照。"""

BRANCH_FORK_SCHEMA = (
    """
    CREATE TABLE action_model_replies (
        node_id TEXT PRIMARY KEY REFERENCES agent_events(node_id),
        text TEXT NOT NULL
    )
    """,
    """
    CREATE TRIGGER immutable_reply BEFORE UPDATE ON action_model_replies
    BEGIN SELECT RAISE(ABORT, 'immutable reply'); END
    """,
    """
    CREATE TRIGGER immutable_message BEFORE UPDATE ON messages
    BEGIN SELECT RAISE(ABORT, 'immutable message'); END
    """,
)

TOOL_HISTORY_SCHEMA = (
    "CREATE INDEX tool_decision ON managed_tool_calls(decision_node_id, position)",
    """
    CREATE TRIGGER immutable_tool_declaration BEFORE UPDATE OF
        turn_id, decision_node_id, call_id, position, tool_name, arguments, visible_text,
        binding_id, tool_ref, target_ref ON managed_tool_calls
    BEGIN SELECT RAISE(ABORT, 'immutable tool declaration'); END
    """,
    """
    CREATE TRIGGER immutable_tool_receipt BEFORE UPDATE ON managed_tool_calls
    WHEN OLD.state='returned'
    BEGIN SELECT RAISE(ABORT, 'immutable tool receipt'); END
    """,
)
