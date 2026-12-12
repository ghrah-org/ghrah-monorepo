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
        FOREIGN KEY (sender_id, sender_branch_id)
            REFERENCES action_chain_branches(agent_id, branch_id),
        CHECK ((kind = 'response') = (reply_to IS NOT NULL)),
        CHECK (sender_is_agent = (sender_branch_id IS NOT NULL)),
        CHECK (sender_is_agent OR sender_turn_id IS NULL),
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
        purpose TEXT NOT NULL DEFAULT 'task' CHECK (purpose IN ('task','supplement','targeted')),
        target_turn_id TEXT REFERENCES turns(turn_id),
        instance_id TEXT,
        error TEXT,
        reply_message_id TEXT UNIQUE,
        submitted_at TEXT,
        started_at TEXT,
        finished_at TEXT,
        execution_generation INTEGER NOT NULL DEFAULT 0 CHECK (execution_generation >= 0),
        exclusive INTEGER NOT NULL DEFAULT 1 CHECK (exclusive IN (0, 1)),
        CHECK ((purpose='targeted') = (target_turn_id IS NOT NULL)),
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
    """
    CREATE TABLE delivery_consumptions (
        delivery_id TEXT PRIMARY KEY REFERENCES deliveries(delivery_id),
        turn_id TEXT NOT NULL REFERENCES turns(turn_id),
        iteration INTEGER NOT NULL CHECK (iteration >= 0),
        position INTEGER NOT NULL CHECK (position >= 0),
        UNIQUE (turn_id, position)
    )
    """,
    "CREATE INDEX targeted_pending ON deliveries(target_turn_id) WHERE state='pending'",
    """
    CREATE TRIGGER expire_targeted AFTER UPDATE OF state ON deliveries
    WHEN NEW.state IN ('completed','failed','interrupted') AND OLD.state != NEW.state
    BEGIN
        UPDATE deliveries SET state='failed', error='TURN_ENDED',
            finished_at=strftime('%Y-%m-%dT%H:%M:%fZ','now')
        WHERE target_turn_id=(SELECT turn_id FROM turns WHERE delivery_id=NEW.delivery_id)
            AND state='pending';
    END
    """,
    "CREATE INDEX agent_delivery_queue ON deliveries(agent_id, state, sequence)",
    "CREATE INDEX branch_delivery_order ON deliveries(branch_id, sequence)",
    """CREATE UNIQUE INDEX processing_delivery ON deliveries(agent_id, branch_id)
       WHERE state = 'processing'""",
)
