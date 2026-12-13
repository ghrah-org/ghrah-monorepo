"""Core 持久结构与当前版本初始化。"""

import sqlite3

from ghrah.agents.retirement import SCHEMA as AGENT_RETIREMENT_SCHEMA
from ghrah.communication.managed_messages import MANAGED_MESSAGE_SCHEMA
from ghrah.communication.room_history import ROOM_HISTORY_SCHEMA
from ghrah.persistence.action_chain_archive_receipts import ARCHIVE_MODEL_RECEIPTS_SCHEMA
from ghrah.persistence.action_chain_cold_schema import (
    ARCHIVE_DIRECTORY_SCHEMA,
    ARCHIVE_INDEX_SCHEMA,
)
from ghrah.persistence.action_chain_storage_schema import ACTION_CHAIN_STORAGE_SCHEMA
from ghrah.persistence.agent_events import TOOL_RECEIVED
from ghrah.persistence.agent_schema import (
    CREATIONS,
    ITERATIONS,
    TIMEOUT,
)
from ghrah.persistence.branch_compaction_schema import (
    BRANCH_COMPACTION_SCHEMA,
    BRANCH_OBSERVATION_SCHEMA,
)
from ghrah.persistence.branch_configuration_schema import (
    BRANCH_CONFIGURATION_SCHEMA,
    TURN_TOOL_SNAPSHOTS,
)
from ghrah.persistence.branch_fork_schema import BRANCH_FORK_SCHEMA, TOOL_HISTORY_SCHEMA
from ghrah.persistence.context_schema import CONTEXT_SCHEMA
from ghrah.persistence.database import APPLICATION_ID, transaction, write_batch
from ghrah.persistence.history_schema import HISTORY_SCHEMA
from ghrah.persistence.human_input_schema import HUMAN_INPUT_SCHEMA
from ghrah.persistence.iteration_schema import ITERATION_SCHEMA
from ghrah.persistence.message_schema import (
    MESSAGE_SCHEMA,
)
from ghrah.persistence.turn_control_schema import TURN_CONTROL_SCHEMA

SCHEMA_VERSION = 45
_MODEL_OPTIONS = "model_options TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(model_options))"
_AGENT_DEFAULT_BINDING = "agent_default INTEGER NOT NULL DEFAULT 1 CHECK (agent_default IN (0, 1))"
AGENT_EXECUTION_POLICIES = """
CREATE TABLE agent_execution_policies (
    agent_id TEXT PRIMARY KEY REFERENCES agents(agent_id),
    configured_slots INTEGER CHECK (configured_slots BETWEEN 1 AND 4),
    revision INTEGER NOT NULL CHECK (revision > 0)
)
"""
MANAGED_TOOL_SCHEMA = """
CREATE TABLE managed_tool_calls (
    turn_id TEXT NOT NULL REFERENCES turns(turn_id),
    model_step INTEGER NOT NULL CHECK (model_step > 0),
    decision_node_id TEXT NOT NULL REFERENCES agent_events(node_id),
    position INTEGER NOT NULL CHECK (position >= 0),
    call_id TEXT NOT NULL,
    tool_name TEXT NOT NULL,
    arguments TEXT NOT NULL CHECK(json_valid(arguments)),
    visible_text TEXT NOT NULL,
    binding_id TEXT,
    tool_ref TEXT,
    target_ref TEXT CHECK (target_ref IS NULL OR json_valid(target_ref)),
    model_generation INTEGER NOT NULL CHECK (model_generation > 0),
    model_instance_id TEXT NOT NULL,
    configuration_node_id TEXT NOT NULL,
    endpoint_revision TEXT,
    execution_generation INTEGER,
    state TEXT NOT NULL DEFAULT 'pending' CHECK (state IN ('pending', 'running', 'returned')),
    ends_turn INTEGER NOT NULL DEFAULT 0 CHECK(ends_turn IN (0,1)),
    effect_state TEXT CHECK(effect_state IN ('none','unknown','reported','unspecified')),
    result TEXT CHECK(result IS NULL OR json_valid(result)),
    error_code TEXT,
    PRIMARY KEY (turn_id, model_step, position),
    UNIQUE (turn_id, call_id),
    CHECK ((binding_id IS NULL) = (tool_ref IS NULL)),
    CHECK ((state = 'pending') = (execution_generation IS NULL)),
    CHECK ((state = 'returned') = (effect_state IS NOT NULL)),
    CHECK ((state = 'returned') = (result IS NOT NULL))
)
"""

MODEL_USAGE_SCHEMA = (
    """
    CREATE TABLE model_usage (
        call_id TEXT PRIMARY KEY,
        agent_id TEXT NOT NULL,
        branch_id TEXT NOT NULL,
        turn_id TEXT NOT NULL REFERENCES turns(turn_id),
        room_id TEXT,
        endpoint TEXT,
        model TEXT,
        purpose TEXT NOT NULL,
        recorded_at INTEGER NOT NULL,
        input_tokens INTEGER,
        output_tokens INTEGER,
        cache_read_tokens INTEGER,
        cache_write_tokens INTEGER,
        execution_generation INTEGER NOT NULL DEFAULT 0 CHECK (execution_generation >= 0),
        FOREIGN KEY (agent_id, branch_id) REFERENCES action_chain_branches(agent_id, branch_id)
    )
    """,
    "CREATE INDEX model_usage_by_branch ON model_usage(branch_id, purpose)",
    "CREATE INDEX model_usage_by_agent ON model_usage (agent_id, recorded_at)",
    "CREATE INDEX model_usage_by_room ON model_usage (agent_id, room_id, recorded_at)",
)


SCHEMA = (
    f"""
    CREATE TABLE agents (
        agent_id TEXT PRIMARY KEY,
        name TEXT NOT NULL UNIQUE,
        template_id TEXT NOT NULL,
        model_endpoint TEXT,
        system_prompt TEXT NOT NULL,
        config_revision INTEGER NOT NULL DEFAULT 0,
        {_MODEL_OPTIONS},
        {ITERATIONS},
        {TIMEOUT}
    )
    """,
    """
    CREATE TABLE agent_runs (
        instance_id TEXT PRIMARY KEY,
        agent_id TEXT NOT NULL REFERENCES agents(agent_id),
        active INTEGER NOT NULL CHECK (active IN (0, 1)),
        UNIQUE (agent_id, instance_id)
    )
    """,
    "CREATE UNIQUE INDEX active_agent_run ON agent_runs (agent_id) WHERE active = 1",
    *MESSAGE_SCHEMA,
    *ROOM_HISTORY_SCHEMA,
    """
    CREATE TABLE ability_packages (
        package TEXT NOT NULL,
        version TEXT NOT NULL,
        definition_digest TEXT,
        PRIMARY KEY (package, version)
    )
    """,
    """
    CREATE TABLE ability_members (
        package TEXT NOT NULL,
        version TEXT NOT NULL,
        member TEXT NOT NULL,
        description TEXT NOT NULL,
        parameters TEXT NOT NULL,
        PRIMARY KEY (package, version, member),
        FOREIGN KEY (package, version) REFERENCES ability_packages(package, version)
    )
    """,
    """
    CREATE TABLE ability_host_settings (
        principal TEXT NOT NULL,
        contract TEXT NOT NULL,
        package TEXT NOT NULL,
        version TEXT NOT NULL,
        enabled INTEGER NOT NULL CHECK (enabled IN (0, 1)),
        PRIMARY KEY (principal, contract, package, version),
        CHECK ((package = '') = (version = ''))
    )
    """,
    """
    CREATE TABLE ability_grants (
        agent_id TEXT NOT NULL REFERENCES agents(agent_id),
        package TEXT NOT NULL,
        version TEXT NOT NULL,
        member TEXT NOT NULL,
        source TEXT NOT NULL CHECK (source IN ('admin', 'template')),
        allowed INTEGER NOT NULL CHECK (allowed IN (0, 1)),
        PRIMARY KEY (agent_id, package, version, member, source),
        FOREIGN KEY (package, version, member) REFERENCES ability_members(package, version, member)
    )
    """,
    """
    CREATE VIEW allowed_tool_grants AS
    SELECT agent_id, package, version, member
    FROM ability_grants
    GROUP BY agent_id, package, version, member
    HAVING COALESCE(
        MAX(CASE WHEN source = 'admin' THEN allowed END),
        MAX(CASE WHEN source = 'template' THEN allowed END)
    ) = 1
    """,
    f"""
    CREATE TABLE tool_bindings (
        binding_id TEXT PRIMARY KEY,
        agent_id TEXT NOT NULL REFERENCES agents(agent_id),
        name TEXT NOT NULL,
        package TEXT NOT NULL,
        version TEXT NOT NULL,
        member TEXT NOT NULL,
        {_AGENT_DEFAULT_BINDING},
        UNIQUE (agent_id, name),
        FOREIGN KEY (package, version, member) REFERENCES ability_members(package, version, member)
    )
    """,
    CREATIONS,
    *MODEL_USAGE_SCHEMA,
    *ACTION_CHAIN_STORAGE_SCHEMA,
    *ARCHIVE_DIRECTORY_SCHEMA,
    ARCHIVE_INDEX_SCHEMA,
    *BRANCH_FORK_SCHEMA,
    *ARCHIVE_MODEL_RECEIPTS_SCHEMA,
    *TURN_CONTROL_SCHEMA,
    AGENT_EXECUTION_POLICIES,
    *CONTEXT_SCHEMA,
    *BRANCH_COMPACTION_SCHEMA,
    *BRANCH_OBSERVATION_SCHEMA,
    *BRANCH_CONFIGURATION_SCHEMA,
    TURN_TOOL_SNAPSHOTS,
    *ITERATION_SCHEMA,
    """
    CREATE TABLE turn_failure_logs (
        turn_id TEXT NOT NULL REFERENCES turns(turn_id),
        generation INTEGER NOT NULL CHECK (generation > 0),
        instance_id TEXT NOT NULL REFERENCES agent_runs(instance_id),
        details TEXT NOT NULL,
        PRIMARY KEY (turn_id, generation)
    )
    """,
    MANAGED_TOOL_SCHEMA,
    """
    CREATE TABLE background_results (
        turn_id TEXT NOT NULL,
        model_step INTEGER NOT NULL,
        position INTEGER NOT NULL,
        task_id TEXT NOT NULL,
        result_ref TEXT NOT NULL,
        delivery_id TEXT NOT NULL UNIQUE REFERENCES deliveries(delivery_id),
        PRIMARY KEY(turn_id,model_step,position,result_ref),
        FOREIGN KEY(turn_id,model_step,position)
            REFERENCES managed_tool_calls(turn_id,model_step,position)
    )
    """,
    *TOOL_HISTORY_SCHEMA,
    TOOL_RECEIVED,
    MANAGED_MESSAGE_SCHEMA,
    *HUMAN_INPUT_SCHEMA,
    *HISTORY_SCHEMA,
    AGENT_RETIREMENT_SCHEMA,
)


def initialize_database(db: sqlite3.Connection) -> None:
    """打开当前 Core 数据库，或在空目录初始化。"""
    db.create_function("write_batch", 0, write_batch)
    owner = db.execute("PRAGMA application_id").fetchone()[0]
    version = db.execute("PRAGMA user_version").fetchone()[0]
    if (owner, version) == (APPLICATION_ID, SCHEMA_VERSION):
        return
    empty = (owner, version) == (0, 0) and db.execute(
        "SELECT 1 FROM sqlite_schema LIMIT 1"
    ).fetchone() is None
    if not empty:
        raise ValueError("Core 数据库版本不兼容，请为当前版本使用新的数据目录")
    with transaction(db):
        for statement in SCHEMA:
            db.execute(statement)
        db.execute(f"PRAGMA application_id = {APPLICATION_ID}")
        db.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
