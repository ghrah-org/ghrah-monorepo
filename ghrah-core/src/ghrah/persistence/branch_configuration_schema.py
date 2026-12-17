"""Agent 根配置、不可变节点配置和分支头的可重建投影。"""

import sqlite3

TURN_TOOL_SNAPSHOTS = """
CREATE TABLE IF NOT EXISTS turn_tool_snapshots (
    turn_id TEXT PRIMARY KEY REFERENCES turns(turn_id),
    configuration_node_id TEXT NOT NULL,
    policy TEXT NOT NULL CHECK (json_valid(policy))
)
"""

BRANCH_CONFIGURATION_SCHEMA = (
    """
    CREATE TABLE agent_configuration_seeds (
        agent_id TEXT PRIMARY KEY REFERENCES agents(agent_id),
        configuration TEXT NOT NULL CHECK (json_valid(configuration))
    )
    """,
    """
    CREATE TABLE node_configurations (
        node_id TEXT PRIMARY KEY REFERENCES action_chain_nodes(node_id),
        configuration TEXT NOT NULL CHECK (json_valid(configuration))
    )
    """,
    """
    CREATE TABLE branch_configuration_snapshots (
        branch_id TEXT PRIMARY KEY REFERENCES action_chain_branches(branch_id),
        head_node_id TEXT NOT NULL,
        source_node_id TEXT NOT NULL REFERENCES action_chain_nodes(node_id),
        origin TEXT NOT NULL CHECK (origin IN ('default', 'node')),
        format_version INTEGER NOT NULL,
        configuration TEXT NOT NULL CHECK (json_valid(configuration))
    )
    """,
    """
    CREATE TRIGGER follow_branch_configuration_head
    AFTER UPDATE OF head_node_id ON action_chain_branches
    WHEN NEW.head_node_id IS NOT NULL
    BEGIN
        UPDATE branch_configuration_snapshots SET head_node_id = NEW.head_node_id
        WHERE branch_id = NEW.branch_id AND head_node_id = OLD.head_node_id;
    END
    """,
)

_SEED_CONFIGURATION = """
    INSERT INTO agent_configuration_seeds (agent_id, configuration)
    SELECT a.agent_id, json_object(
        'model_endpoint', a.model_endpoint, 'system_prompt', a.system_prompt,
        'model_options', json(a.model_options),
        'max_iterations', a.max_iterations,
        'communication_timeout', a.communication_timeout,
        'tool_mode', 'inherit',
        'abilities', json(COALESCE((SELECT json_group_array(json_object(
            'package', CASE WHEN COALESCE(json_extract(m.value, '$.name'), '') = ''
                THEN json_extract(m.value, '$.namespace')
                ELSE json_extract(m.value, '$.namespace') || '.'
                     || json_extract(m.value, '$.name') END,
            'version', json_extract(m.value, '$.version'),
            'member', json_extract(m.value, '$.member')
        )) FROM json_each((SELECT i.members FROM agent_instances i
                           WHERE i.agent_id = a.agent_id)) AS m
           WHERE json_extract(m.value, '$.axes.bind') = 1), '[]')),
        'bindings', json('[]')
    )
    FROM agents a
"""


def seed_agent_configuration(db: sqlite3.Connection, agent_id: str) -> None:
    """固定 Agent 创建时的根配置。"""
    db.execute(_SEED_CONFIGURATION + " WHERE a.agent_id = ?", (agent_id,))
