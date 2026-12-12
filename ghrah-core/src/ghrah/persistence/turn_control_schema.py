"""分支轮次的暂停意图、可续跑检查点和操作幂等键。"""

TURN_CONTROL_SCHEMA = (
    """
    CREATE TABLE turn_pauses (
        delivery_id TEXT NOT NULL REFERENCES deliveries(delivery_id),
        generation INTEGER NOT NULL CHECK (generation > 0),
        held INTEGER NOT NULL DEFAULT 0 CHECK(held IN (0,1)),
        mode TEXT NOT NULL CHECK (mode IN ('soft', 'hard')),
        head_node_id TEXT REFERENCES action_chain_nodes(node_id),
        checkpoint TEXT CHECK (json_valid(checkpoint)),
        CHECK ((head_node_id IS NULL) = (checkpoint IS NULL)),
        PRIMARY KEY (delivery_id, generation)
    )
    """,
    """
    CREATE TABLE turn_control_requests (
        delivery_id TEXT NOT NULL REFERENCES deliveries(delivery_id),
        request_id TEXT NOT NULL,
        signature TEXT NOT NULL,
        PRIMARY KEY (delivery_id, request_id)
    )
    """,
)
