"""轮次起点和结算记录跨冷热节点保留。"""

from ghrah.legacy.persistence.action_chain_schema import ACTION_CHAIN_SCHEMA

_TURN_ORIGINS = """
CREATE TABLE action_chain_turn_origins (
    turn_id TEXT PRIMARY KEY REFERENCES turns(turn_id),
    agent_id TEXT NOT NULL,
    branch_id TEXT NOT NULL,
    start_node_id TEXT NOT NULL UNIQUE,
    parent_node_id TEXT NOT NULL,
    FOREIGN KEY (agent_id, branch_id) REFERENCES action_chain_branches(agent_id, branch_id)
)
"""
_SAVE_ORIGIN = """
CREATE TRIGGER action_chain_save_origin AFTER INSERT ON action_chain_nodes
WHEN NEW.kind = 'turn_started'
BEGIN
    INSERT INTO action_chain_turn_origins
    VALUES (NEW.turn_id, NEW.agent_id, NEW.branch_id, NEW.node_id, NEW.parent_node_id);
END
"""
ACTION_CHAIN_STORAGE_SCHEMA = (
    *ACTION_CHAIN_SCHEMA,
    _TURN_ORIGINS,
    _SAVE_ORIGIN,
    """
    CREATE TRIGGER action_chain_check_turn BEFORE INSERT ON action_chain_nodes
    WHEN NEW.turn_id IS NOT NULL AND NOT EXISTS (
        SELECT 1 FROM turns t JOIN deliveries d USING (delivery_id)
        WHERE t.turn_id = NEW.turn_id AND d.agent_id = NEW.agent_id
            AND d.branch_id = NEW.branch_id AND d.instance_id = NEW.instance_id
            AND d.execution_generation = NEW.execution_generation
    )
    BEGIN
        SELECT RAISE(ABORT, 'action chain node must belong to its turn branch and instance');
    END
    """,
    """
    CREATE TRIGGER action_chain_settle_turn AFTER UPDATE OF state ON deliveries
    WHEN OLD.state IN ('processing', 'paused', 'resume_queued')
        AND NEW.state IN ('completed', 'failed', 'interrupted')
    BEGIN
        INSERT INTO action_chain_nodes (
            node_id, agent_id, branch_id, parent_node_id, turn_id, instance_id, kind, error_code,
            execution_generation
        )
        SELECT 'end-' || NEW.delivery_id, n.agent_id, n.branch_id, b.head_node_id,
               t.turn_id, OLD.instance_id, 'turn_' || NEW.state, NEW.error, OLD.execution_generation
        FROM turns t JOIN action_chain_turn_origins n USING (turn_id)
        JOIN action_chain_branches b ON b.branch_id = n.branch_id
        WHERE t.delivery_id = NEW.delivery_id;
    END
    """,
)
