"""分支待采用版本、逻辑模型请求与物理尝试。"""

ITERATION_SCHEMA = (
    """
    CREATE TABLE branch_configuration_updates (
        sequence INTEGER PRIMARY KEY,
        branch_id TEXT NOT NULL REFERENCES action_chain_branches(branch_id),
        request_id TEXT NOT NULL,
        revision TEXT NOT NULL UNIQUE,
        expected_head TEXT NOT NULL REFERENCES agent_events(node_id),
        expected_revision TEXT NOT NULL,
        configuration TEXT NOT NULL CHECK(json_valid(configuration)),
        adopted_node_id TEXT REFERENCES agent_events(node_id),
        UNIQUE (branch_id,request_id)
    )
    """,
    """CREATE INDEX pending_configuration ON branch_configuration_updates(branch_id,sequence)
       WHERE adopted_node_id IS NULL""",
    """
    CREATE TABLE model_iterations (
        turn_id TEXT NOT NULL,
        iteration INTEGER NOT NULL CHECK(iteration>=0),
        request_id TEXT NOT NULL UNIQUE,
        base_node_id TEXT NOT NULL REFERENCES agent_events(node_id),
        state_node_id TEXT NOT NULL REFERENCES agent_events(node_id),
        delivery_cutoff INTEGER NOT NULL,
        configuration_cutoff INTEGER NOT NULL,
        delivery_ids TEXT NOT NULL CHECK(json_valid(delivery_ids)),
        checkpoint TEXT NOT NULL CHECK(json_valid(checkpoint)),
        managed INTEGER NOT NULL CHECK(managed IN (0,1)),
        PRIMARY KEY (turn_id,iteration),
        FOREIGN KEY (turn_id,iteration) REFERENCES turn_tool_snapshots(turn_id,iteration)
    )
    """,
    """
    CREATE TABLE model_attempts (
        call_id TEXT PRIMARY KEY,
        request_id TEXT NOT NULL REFERENCES model_iterations(request_id),
        instance_id TEXT NOT NULL REFERENCES agent_runs(instance_id),
        generation INTEGER NOT NULL,
        status TEXT NOT NULL CHECK(status IN ('prepared','dispatched','replied','interrupted'))
    )
    """,
    "CREATE INDEX request_attempts ON model_attempts(request_id)",
    "CREATE UNIQUE INDEX attempt_identity ON model_attempts(request_id,call_id)",
    """
    CREATE TABLE model_receipts (
        request_id TEXT NOT NULL,
        call_id TEXT PRIMARY KEY,
        payload TEXT NOT NULL CHECK(json_valid(payload)),
        adopted INTEGER NOT NULL DEFAULT 0 CHECK(adopted IN (0,1)),
        FOREIGN KEY(request_id,call_id) REFERENCES model_attempts(request_id,call_id)
    )
    """,
    "CREATE UNIQUE INDEX adopted_reply ON model_receipts(request_id) WHERE adopted=1",
    """
    CREATE TRIGGER guard_model_receipt BEFORE UPDATE ON model_receipts
    WHEN OLD.adopted=1 OR NEW.payload<>OLD.payload OR NEW.call_id<>OLD.call_id
        OR NEW.request_id<>OLD.request_id
    BEGIN SELECT RAISE(ABORT,'immutable model receipt'); END
    """,
    """
    CREATE TRIGGER record_model_reply AFTER INSERT ON agent_events
    WHEN NEW.kind='model_replied'
    BEGIN
        UPDATE model_attempts SET status='replied' WHERE call_id=NEW.call_id
            AND generation=NEW.execution_generation AND instance_id=NEW.instance_id;
    END
    """,
)
