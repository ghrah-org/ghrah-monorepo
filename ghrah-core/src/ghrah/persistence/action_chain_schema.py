"""Core 的会话分支、节点及投递终态的原子记录。"""

ACTION_CHAIN_CHECK_TURN = """
    CREATE TRIGGER action_chain_check_turn BEFORE INSERT ON action_chain_nodes
    WHEN NEW.turn_id IS NOT NULL AND NOT EXISTS (
        SELECT 1 FROM turns t JOIN deliveries d USING (delivery_id)
        WHERE t.turn_id = NEW.turn_id AND d.session_id = NEW.session_id
            AND d.branch_id = NEW.branch_id AND d.instance_id = NEW.instance_id
    )
    BEGIN
        SELECT RAISE(ABORT, 'action chain node must belong to its turn branch and instance');
    END
    """

ACTION_CHAIN_SETTLE_TURN = """
    CREATE TRIGGER action_chain_settle_turn AFTER UPDATE OF state ON deliveries
    WHEN OLD.state = 'processing' AND NEW.state IN ('completed', 'failed', 'interrupted')
    BEGIN
        INSERT INTO action_chain_nodes (
            node_id, session_id, branch_id, parent_node_id, turn_id, instance_id, kind, error_code
        )
        SELECT 'end-' || NEW.delivery_id, n.session_id, n.branch_id, b.head_node_id,
               t.turn_id, OLD.instance_id, 'turn_' || NEW.state, NEW.error
        FROM turns t JOIN action_chain_nodes n ON n.turn_id = t.turn_id AND n.kind = 'turn_started'
        JOIN action_chain_branches b ON b.branch_id = n.branch_id
        WHERE t.delivery_id = NEW.delivery_id;
    END
    """

ACTION_CHAIN_SCHEMA = (
    """
    CREATE TABLE action_chain_branches (
        branch_id TEXT PRIMARY KEY,
        session_id TEXT NOT NULL REFERENCES sessions(session_id),
        name TEXT NOT NULL,
        head_node_id TEXT,
        UNIQUE (session_id, name),
        UNIQUE (session_id, branch_id),
        FOREIGN KEY (session_id, head_node_id) REFERENCES action_chain_nodes(session_id, node_id)
    )
    """,
    """
    CREATE TABLE action_chain_nodes (
        sequence INTEGER PRIMARY KEY,
        node_id TEXT NOT NULL UNIQUE,
        session_id TEXT NOT NULL,
        branch_id TEXT NOT NULL,
        parent_node_id TEXT,
        turn_id TEXT REFERENCES turns(turn_id),
        instance_id TEXT REFERENCES agent_runs(instance_id),
        kind TEXT NOT NULL CHECK (kind IN (
            'root', 'turn_started', 'model_requested', 'model_replied',
            'tool_requested', 'tool_returned', 'turn_completed', 'turn_failed', 'turn_interrupted'
        )),
        recorded_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
        call_id TEXT,
        tool_name TEXT,
        error_code TEXT,
        UNIQUE (session_id, node_id),
        FOREIGN KEY (session_id, branch_id) REFERENCES action_chain_branches(session_id, branch_id),
        FOREIGN KEY (session_id, parent_node_id) REFERENCES action_chain_nodes(session_id, node_id),
        CHECK ((kind = 'root') = (parent_node_id IS NULL)),
        CHECK ((kind = 'root') = (turn_id IS NULL)),
        CHECK ((kind = 'root') = (instance_id IS NULL))
    )
    """,
    "CREATE UNIQUE INDEX action_chain_root ON action_chain_nodes(session_id) WHERE kind = 'root'",
    """
    CREATE UNIQUE INDEX action_chain_turn_start ON action_chain_nodes(turn_id)
    WHERE kind = 'turn_started'
    """,
    "CREATE INDEX action_chain_branch_history ON action_chain_nodes(branch_id, sequence)",
    """
    CREATE TRIGGER action_chain_check_parent BEFORE INSERT ON action_chain_nodes
    WHEN NEW.parent_node_id IS NOT (
        SELECT head_node_id FROM action_chain_branches WHERE branch_id = NEW.branch_id
    )
    BEGIN
        SELECT RAISE(ABORT, 'action chain parent must be the current branch head');
    END
    """,
    """
    CREATE TRIGGER action_chain_advance_head AFTER INSERT ON action_chain_nodes
    BEGIN
        UPDATE action_chain_branches SET head_node_id = NEW.node_id WHERE branch_id = NEW.branch_id;
    END
    """,
)

ACTION_CHAIN_TRIGGERS = (ACTION_CHAIN_CHECK_TURN, ACTION_CHAIN_SETTLE_TURN)
