"""分支压缩请求与不可变摘要版本。"""

BRANCH_COMPACTION_SCHEMA = (
    """
    CREATE TABLE branch_compaction_requests (
        sequence INTEGER PRIMARY KEY,
        agent_id TEXT NOT NULL REFERENCES agents(agent_id),
        branch_id TEXT NOT NULL,
        request_id TEXT NOT NULL,
        expected_head TEXT NOT NULL,
        after_delivery INTEGER NOT NULL CHECK (after_delivery >= 0),
        state TEXT NOT NULL CHECK (state IN ('queued', 'running', 'done', 'failed')),
        instance_id TEXT,
        error TEXT,
        summary_node_id TEXT,
        UNIQUE (agent_id, request_id),
        FOREIGN KEY (agent_id, branch_id) REFERENCES action_chain_branches(agent_id, branch_id),
        FOREIGN KEY (agent_id, instance_id) REFERENCES agent_runs(agent_id, instance_id),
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
        agent_id TEXT NOT NULL,
        branch_id TEXT NOT NULL,
        previous_node_id TEXT REFERENCES branch_summary_versions(node_id),
        first_turn_id TEXT NOT NULL REFERENCES turns(turn_id),
        last_turn_id TEXT NOT NULL REFERENCES turns(turn_id),
        through_sequence INTEGER NOT NULL CHECK (through_sequence > 0),
        summary TEXT NOT NULL,
        retained_nodes TEXT NOT NULL DEFAULT '[]' CHECK (json_valid(retained_nodes)),
        model_endpoint TEXT,
        endpoint_revision TEXT,
        FOREIGN KEY (agent_id, branch_id) REFERENCES action_chain_branches(agent_id, branch_id)
    )
    """,
    """
    CREATE TRIGGER immutable_summary BEFORE UPDATE ON branch_summary_versions
    BEGIN SELECT RAISE(ABORT, 'immutable summary'); END
    """,
    """
    CREATE TABLE model_history_selections (
        request_event_id TEXT PRIMARY KEY REFERENCES agent_events(event_id),
        replacements TEXT NOT NULL CHECK(json_valid(replacements))
    )
    """,
    "CREATE INDEX branch_summary_agent ON branch_summary_versions(agent_id)",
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
        budget_observed_at TEXT,
        budget_compaction_threshold INTEGER,
        automatic_delivery_id TEXT REFERENCES deliveries(delivery_id),
        automatic_generation INTEGER,
        automatic_state TEXT
            CHECK (automatic_state IN ('running', 'compacted', 'unchanged', 'failed')),
        automatic_reason TEXT
    )
    """,
)
