"""会话初始配置、不可变节点配置和分支头的可重建投影。"""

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
    CREATE TABLE session_configuration_seeds (
        session_id TEXT PRIMARY KEY REFERENCES sessions(session_id),
        origin TEXT NOT NULL CHECK (origin IN ('default', 'migration')),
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
        head_node_id TEXT NOT NULL REFERENCES action_chain_nodes(node_id),
        source_node_id TEXT NOT NULL REFERENCES action_chain_nodes(node_id),
        origin TEXT NOT NULL CHECK (origin IN ('default', 'migration', 'node')),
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
    INSERT INTO session_configuration_seeds (session_id, origin, configuration)
    SELECT s.session_id, {origin}, json_object(
        'model_endpoint', a.model_endpoint, 'system_prompt', a.system_prompt,
        'model_options', json(a.model_options),
        'max_iterations', COALESCE(p.max_iterations, -1),
        'communication_timeout', COALESCE(p.communication_timeout, 300.0),
        'tool_mode', {tool_mode},
        'abilities', json((SELECT json_group_array(json_object(
            'package', g.package, 'version', g.version, 'member', g.member
        )) FROM (SELECT package, version, member FROM allowed_tool_grants
                 WHERE agent_id = s.agent_id ORDER BY package, version, member) g)),
        'bindings', json((SELECT json_group_array(json_object(
            'name', t.name, 'ref', json_object('package', t.package,
                                               'version', t.version, 'member', t.member)
        )) FROM (SELECT name, package, version, member FROM tool_bindings
                 WHERE agent_id = s.agent_id AND {tool_mode} = 'override' ORDER BY name) t))
    )
    FROM sessions s JOIN agents a USING (agent_id)
    LEFT JOIN project_agent_sources p USING (agent_id)
"""

SEED_NEW_SESSION = """
    CREATE TRIGGER seed_session_configuration AFTER INSERT ON sessions
    BEGIN
        {seed} WHERE s.session_id = NEW.session_id;
    END
""".format(seed=_SEED_CONFIGURATION.format(origin="'default'", tool_mode="'inherit'"))


def replace_session_seed_trigger(db: sqlite3.Connection) -> None:
    """在调用方事务内刷新会话初始化触发器。"""
    db.execute("DROP TRIGGER IF EXISTS seed_session_configuration")
    db.execute(SEED_NEW_SESSION)


def migrate_branch_configurations(db: sqlite3.Connection) -> None:
    """以迁移时的 Agent 配置为历史根基线，并回填现有分支快照。"""
    db.execute(_SEED_CONFIGURATION.format(origin="'migration'", tool_mode="'override'"))
    db.execute("""
        INSERT INTO branch_configuration_snapshots (
            branch_id, head_node_id, source_node_id, origin, format_version, configuration
        )
        SELECT b.branch_id, b.head_node_id, n.node_id, s.origin, 1, s.configuration
        FROM action_chain_branches b JOIN session_configuration_seeds s USING (session_id)
        JOIN action_chain_nodes n ON n.session_id = b.session_id AND n.kind = 'root'
        WHERE b.head_node_id IS NOT NULL
    """)
