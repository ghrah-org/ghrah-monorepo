"""会话摘要与管理请求的 Core 持久事实。"""

CONTEXT_SCHEMA = (
    """
    CREATE TABLE context_checkpoints (
        session_id TEXT PRIMARY KEY REFERENCES sessions(session_id),
        project_id TEXT,
        room_id TEXT,
        through_sequence INTEGER NOT NULL CHECK (through_sequence > 0),
        summary TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE context_requests (
        agent_id TEXT NOT NULL REFERENCES agents(agent_id),
        request_id TEXT NOT NULL,
        action TEXT NOT NULL,
        signature TEXT NOT NULL,
        state TEXT NOT NULL CHECK (state IN ('running', 'done', 'failed')),
        value TEXT NOT NULL,
        PRIMARY KEY (agent_id, request_id)
    )
    """,
    "CREATE UNIQUE INDEX context_busy_agent ON context_requests(agent_id) WHERE state = 'running'",
)
