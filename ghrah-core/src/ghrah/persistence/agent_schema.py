"""按调用主体隔离的 Agent 创建回执与运行参数。"""

CREATIONS = """
CREATE TABLE agent_creations (
    agent_id TEXT PRIMARY KEY REFERENCES agents(agent_id),
    principal TEXT NOT NULL CHECK (length(principal) > 0),
    request_id TEXT NOT NULL,
    fingerprint TEXT NOT NULL,
    name TEXT NOT NULL,
    UNIQUE(principal, request_id),
    UNIQUE(principal, name)
)
"""
ITERATIONS = "max_iterations INTEGER NOT NULL DEFAULT -1 CHECK (max_iterations >= -1)"
TIMEOUT = "communication_timeout REAL NOT NULL DEFAULT 300.0 CHECK (communication_timeout >= -1)"
