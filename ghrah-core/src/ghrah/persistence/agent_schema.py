"""Agent 创建回执与运行参数，兼容已有的 v35 数据。"""

import sqlite3

CREATIONS = """
CREATE TABLE agent_creations (
    agent_id TEXT PRIMARY KEY REFERENCES agents(agent_id),
    principal TEXT NOT NULL,
    request_id TEXT NOT NULL,
    fingerprint TEXT NOT NULL,
    name TEXT NOT NULL,
    UNIQUE(principal, request_id),
    UNIQUE(principal, name)
)
"""
PROJECT_SOURCES = """
CREATE TABLE project_agent_sources (
    agent_id TEXT PRIMARY KEY REFERENCES agents(agent_id),
    project_id TEXT NOT NULL,
    template_revision INTEGER NOT NULL CHECK (template_revision > 0)
)
"""
ITERATIONS = "max_iterations INTEGER NOT NULL DEFAULT -1 CHECK (max_iterations >= -1)"
TIMEOUT = "communication_timeout REAL NOT NULL DEFAULT 300.0 CHECK (communication_timeout >= -1)"


def upgrade_agent_configuration(db: sqlite3.Connection) -> None:
    """保留原 Agent、分支与创建摘要，旧受管请求单独使用空主体。"""
    # 只有版本标记、缺失关键表的目录不能升级后冒充可用数据。
    required = {
        "agents",
        "agent_runs",
        "project_agent_sources",
        "retired_agents",
        "agent_configuration_seeds",
        "action_chain_branches",
        "agent_execution_policies",
        "tool_bindings",
        "ability_grants",
        "turns",
        "deliveries",
    }
    tables = {row[0] for row in db.execute("SELECT name FROM sqlite_schema WHERE type = 'table'")}
    if not required <= tables:
        raise ValueError("Core 数据库版本不兼容，请为当前版本使用新的数据目录")
    db.execute(f"ALTER TABLE agents ADD COLUMN {ITERATIONS}")
    db.execute(f"ALTER TABLE agents ADD COLUMN {TIMEOUT}")
    db.execute(CREATIONS)
    db.execute("""
        INSERT INTO agent_creations (agent_id, principal, request_id, fingerprint, name)
        SELECT p.agent_id, '', p.request_id, p.fingerprint, a.name
          FROM project_agent_sources p JOIN agents a USING (agent_id)
    """)
    db.execute("""
        UPDATE agents SET max_iterations = p.max_iterations,
                          communication_timeout = p.communication_timeout
          FROM project_agent_sources p WHERE p.agent_id = agents.agent_id
    """)
    db.execute("ALTER TABLE project_agent_sources RENAME TO old_agent_sources")
    db.execute(PROJECT_SOURCES)
    db.execute("""
        INSERT INTO project_agent_sources (agent_id, project_id, template_revision)
        SELECT agent_id, project_id, template_revision FROM old_agent_sources
    """)
    db.execute("DROP TABLE old_agent_sources")
    if db.execute("PRAGMA foreign_key_check").fetchone():
        raise ValueError("Agent 配置迁移后引用不完整")
