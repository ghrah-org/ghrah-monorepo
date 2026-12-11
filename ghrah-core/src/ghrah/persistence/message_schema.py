"""消息、投递和轮次的 SQLite 结构。"""

MESSAGE_SCHEMA = (
    """
    CREATE TABLE messages (
        message_id TEXT PRIMARY KEY,
        sender_id TEXT NOT NULL,
        sender_is_agent INTEGER NOT NULL CHECK (sender_is_agent IN (0, 1)),
        sender_branch_id TEXT,
        sender_turn_id TEXT REFERENCES turns(turn_id),
        client_request_id TEXT,
        text TEXT NOT NULL,
        blocks TEXT NOT NULL DEFAULT '[]',
        kind TEXT NOT NULL CHECK (kind IN ('request', 'notification', 'response')),
        reply_to TEXT REFERENCES messages(message_id),
        project_id TEXT,
        room_id TEXT,
        room_explicit_target INTEGER NOT NULL DEFAULT 0 CHECK (room_explicit_target IN (0, 1)),
        FOREIGN KEY (sender_id, sender_branch_id)
            REFERENCES action_chain_branches(agent_id, branch_id),
        CHECK ((kind = 'response') = (reply_to IS NOT NULL)),
        CHECK (sender_is_agent = (sender_branch_id IS NOT NULL)),
        CHECK (sender_is_agent OR sender_turn_id IS NULL),
        CHECK ((project_id IS NULL) = (room_id IS NULL)),
        UNIQUE (sender_is_agent, sender_id, client_request_id),
        UNIQUE (message_id, reply_to, sender_id, sender_branch_id)
    )
    """,
    """
    CREATE TABLE deliveries (
        sequence INTEGER PRIMARY KEY,
        delivery_id TEXT NOT NULL UNIQUE,
        message_id TEXT NOT NULL REFERENCES messages(message_id),
        agent_id TEXT NOT NULL,
        branch_id TEXT NOT NULL,
        state TEXT NOT NULL CHECK (state IN (
            'pending', 'processing', 'completed', 'failed', 'interrupted', 'paused', 'resume_queued'
        )),
        instance_id TEXT,
        error TEXT,
        reply_message_id TEXT UNIQUE,
        submitted_at TEXT,
        started_at TEXT,
        finished_at TEXT,
        execution_generation INTEGER NOT NULL DEFAULT 0 CHECK (execution_generation >= 0),
        exclusive INTEGER NOT NULL DEFAULT 1 CHECK (exclusive IN (0, 1)),
        UNIQUE (message_id, branch_id),
        FOREIGN KEY (agent_id, branch_id) REFERENCES action_chain_branches(agent_id, branch_id),
        FOREIGN KEY (agent_id, instance_id) REFERENCES agent_runs(agent_id, instance_id),
        FOREIGN KEY (reply_message_id, message_id, agent_id, branch_id)
            REFERENCES messages(message_id, reply_to, sender_id, sender_branch_id),
        CHECK (state <> 'processing' OR instance_id IS NOT NULL),
        CHECK (reply_message_id IS NULL OR state = 'completed')
    )
    """,
    """
    CREATE TABLE turns (
        turn_id TEXT PRIMARY KEY,
        delivery_id TEXT NOT NULL UNIQUE REFERENCES deliveries(delivery_id)
    )
    """,
    "CREATE INDEX room_message_scope ON messages(project_id, room_id)",
    "CREATE INDEX agent_delivery_queue ON deliveries(agent_id, state, sequence)",
    "CREATE INDEX branch_delivery_order ON deliveries(branch_id, sequence)",
    """CREATE UNIQUE INDEX processing_delivery ON deliveries(agent_id, branch_id)
       WHERE state = 'processing'""",
)
