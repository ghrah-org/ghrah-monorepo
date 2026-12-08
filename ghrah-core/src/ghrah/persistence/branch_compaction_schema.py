"""分支压缩请求与不可变摘要版本。"""

BRANCH_COMPACTION_SCHEMA = (
    """
    CREATE TABLE branch_compaction_requests (
        sequence INTEGER PRIMARY KEY,
        agent_id TEXT NOT NULL REFERENCES agents(agent_id),
        session_id TEXT NOT NULL,
        branch_id TEXT NOT NULL,
        request_id TEXT NOT NULL,
        expected_head TEXT NOT NULL,
        after_delivery INTEGER NOT NULL CHECK (after_delivery >= 0),
        state TEXT NOT NULL CHECK (state IN ('queued', 'running', 'done', 'failed')),
        instance_id TEXT,
        error TEXT,
        summary_node_id TEXT,
        UNIQUE (agent_id, request_id),
        FOREIGN KEY (session_id, branch_id) REFERENCES action_chain_branches(session_id, branch_id),
        FOREIGN KEY (agent_id, instance_id) REFERENCES agent_runs(agent_id, instance_id),
        FOREIGN KEY (session_id, expected_head) REFERENCES action_chain_nodes(session_id, node_id),
        FOREIGN KEY (summary_node_id) REFERENCES branch_summary_versions(node_id),
        CHECK (state <> 'running' OR instance_id IS NOT NULL),
        CHECK ((state = 'failed') = (error IS NOT NULL))
    )
    """,
    "CREATE INDEX branch_compaction_queue ON branch_compaction_requests(agent_id, state, sequence)",
    "CREATE INDEX branch_compaction_history ON branch_compaction_requests(branch_id, sequence)",
    """CREATE UNIQUE INDEX branch_compaction_active ON branch_compaction_requests(branch_id)
       WHERE state = 'running'""",
    """
    CREATE TABLE branch_summary_versions (
        node_id TEXT PRIMARY KEY REFERENCES action_chain_nodes(node_id),
        session_id TEXT NOT NULL REFERENCES sessions(session_id),
        project_id TEXT,
        room_id TEXT,
        previous_node_id TEXT REFERENCES branch_summary_versions(node_id),
        first_turn_id TEXT NOT NULL REFERENCES turns(turn_id),
        last_turn_id TEXT NOT NULL REFERENCES turns(turn_id),
        through_sequence INTEGER NOT NULL CHECK (through_sequence > 0),
        summary TEXT NOT NULL,
        model_endpoint TEXT,
        endpoint_revision TEXT,
        CHECK ((project_id IS NULL) = (room_id IS NULL))
    )
    """,
    "CREATE INDEX branch_summary_session ON branch_summary_versions(session_id)",
)

BRANCH_OBSERVATION_SCHEMA = (
    """
    CREATE TABLE branch_context_observations (
        branch_id TEXT PRIMARY KEY REFERENCES action_chain_branches(branch_id),
        encoded_bytes INTEGER,
        ipc_limit_bytes INTEGER,
        estimated_input_tokens INTEGER,
        context_window_tokens INTEGER,
        reserved_output_tokens INTEGER,
        budget_model_endpoint TEXT,
        automatic_delivery_id TEXT REFERENCES deliveries(delivery_id),
        automatic_generation INTEGER,
        automatic_state TEXT
            CHECK (automatic_state IN ('running', 'compacted', 'unchanged', 'failed')),
        automatic_reason TEXT
    )
    """,
    "ALTER TABLE model_usage ADD COLUMN branch_id TEXT REFERENCES action_chain_branches(branch_id)",
    """UPDATE model_usage AS usage SET branch_id = (
           SELECT d.branch_id FROM turns t JOIN deliveries d USING (delivery_id)
           WHERE t.turn_id = usage.turn_id
       ) WHERE purpose = 'dialogue'""",
    "CREATE INDEX model_usage_by_branch ON model_usage(branch_id, purpose)",
)
