"""轮次起点和结算记录跨冷热节点保留。"""

from .action_chain_schema import ACTION_CHAIN_SCHEMA
from .agent_events import EVENT_SCHEMA

_TURN_ORIGINS = """
CREATE TABLE action_chain_turn_origins (
    turn_id TEXT PRIMARY KEY REFERENCES turns(turn_id),
    agent_id TEXT NOT NULL,
    branch_id TEXT NOT NULL,
    parent_node_id TEXT NOT NULL,
    FOREIGN KEY (agent_id, branch_id) REFERENCES action_chain_branches(agent_id, branch_id)
)
"""
ACTION_CHAIN_STORAGE_SCHEMA = (
    *ACTION_CHAIN_SCHEMA,
    *EVENT_SCHEMA,
    _TURN_ORIGINS,
    """
    CREATE TRIGGER action_chain_check_turn BEFORE INSERT ON action_chain_nodes
    WHEN NEW.turn_id IS NOT NULL AND NOT EXISTS (
        SELECT 1 FROM turns t JOIN deliveries d USING (delivery_id)
        WHERE t.turn_id = NEW.turn_id AND d.agent_id = NEW.agent_id
            AND d.branch_id = NEW.branch_id AND d.instance_id = NEW.instance_id
            AND d.execution_generation = NEW.execution_generation AND d.state='processing'
            AND EXISTS (SELECT 1 FROM agent_runs r WHERE r.instance_id=d.instance_id
                        AND r.agent_id=d.agent_id AND r.active)
    )
    BEGIN
        SELECT RAISE(ABORT, 'action chain node must belong to its turn branch and instance');
    END
    """,
)
