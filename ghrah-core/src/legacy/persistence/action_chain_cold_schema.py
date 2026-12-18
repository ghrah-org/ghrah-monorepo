"""发布到冷归档的节点目录及索引。"""

ARCHIVE_DIRECTORY_SCHEMA = (
    """
    CREATE TABLE IF NOT EXISTS action_archive_batches (
        agent_id TEXT NOT NULL REFERENCES agents(agent_id),
        request_id TEXT NOT NULL,
        branch_id TEXT NOT NULL,
        keep_recent INTEGER NOT NULL CHECK (keep_recent >= 0),
        previous_end INTEGER NOT NULL CHECK (previous_end >= 0),
        published_end INTEGER NOT NULL CHECK (published_end > previous_end),
        index_id TEXT NOT NULL,
        PRIMARY KEY (agent_id, request_id),
        UNIQUE (agent_id, published_end),
        UNIQUE (agent_id, request_id, branch_id),
        FOREIGN KEY (agent_id, branch_id) REFERENCES action_chain_branches(agent_id, branch_id)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS action_archive_blocks (
        agent_id TEXT NOT NULL,
        request_id TEXT NOT NULL,
        branch_id TEXT NOT NULL,
        first_sequence INTEGER NOT NULL CHECK (first_sequence > 0),
        last_sequence INTEGER NOT NULL CHECK (last_sequence >= first_sequence),
        node_count INTEGER NOT NULL CHECK (node_count BETWEEN 1 AND 512),
        parent_node_id TEXT,
        byte_offset INTEGER NOT NULL CHECK (byte_offset >= 0),
        byte_length INTEGER NOT NULL CHECK (byte_length > 0),
        digest TEXT NOT NULL,
        PRIMARY KEY (agent_id, branch_id, first_sequence),
        FOREIGN KEY (agent_id, request_id, branch_id)
            REFERENCES action_archive_batches(agent_id, request_id, branch_id),
        FOREIGN KEY (agent_id, branch_id) REFERENCES action_chain_branches(agent_id, branch_id)
    )
    """,
    "CREATE INDEX IF NOT EXISTS action_archive_batch "
    "ON action_archive_blocks(agent_id, request_id, byte_offset)",
    """
    CREATE TABLE IF NOT EXISTS action_archive_turn_ends (
        turn_id TEXT PRIMARY KEY REFERENCES turns(turn_id),
        node_id TEXT NOT NULL UNIQUE
    )
    """,
)


ARCHIVE_INDEX_SCHEMA = """
CREATE TABLE IF NOT EXISTS action_archive_indexes (
    agent_id TEXT NOT NULL REFERENCES agents(agent_id),
    index_id TEXT NOT NULL,
    level INTEGER NOT NULL CHECK (level >= 0),
    entry_count INTEGER NOT NULL CHECK (entry_count BETWEEN 1 AND 65536),
    PRIMARY KEY (agent_id, index_id)
)
"""
