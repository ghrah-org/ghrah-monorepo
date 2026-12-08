"""轮次续点所关联的人类输入记录。"""

HUMAN_INPUT_SCHEMA = (
    """CREATE TABLE human_input_requests (
        request_id TEXT PRIMARY KEY,
        turn_id TEXT NOT NULL,
        model_step INTEGER NOT NULL,
        position INTEGER NOT NULL,
        kind TEXT NOT NULL,
        prompt TEXT NOT NULL,
        expires_at INTEGER NOT NULL,
        status TEXT NOT NULL CHECK (status IN
            ('pending', 'responded', 'cancelled', 'expired', 'orphaned')),
        response TEXT CHECK ((status = 'responded') = (response IS NOT NULL)),
        UNIQUE (turn_id, model_step, position),
        FOREIGN KEY (turn_id, model_step, position)
            REFERENCES managed_tool_calls(turn_id, model_step, position)
    )""",
    "CREATE UNIQUE INDEX human_input_pending_turn ON human_input_requests(turn_id) "
    "WHERE status = 'pending'",
    "CREATE INDEX human_input_pending_deadline ON human_input_requests(expires_at) "
    "WHERE status = 'pending'",
)
