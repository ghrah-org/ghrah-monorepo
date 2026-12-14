"""Branch 管理请求的 Core 持久事实。"""

CONTEXT_SCHEMA = (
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
)
