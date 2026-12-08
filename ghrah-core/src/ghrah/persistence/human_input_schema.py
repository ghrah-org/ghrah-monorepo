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

# 旧运行时可以用普通继续预约仍在审批的轮次。仅撤下尚未启动的预约。
RESTORE_PENDING_INPUT_WAIT = """
UPDATE deliveries SET state = 'paused', error = 'WAITING_HUMAN_INPUT'
WHERE state = 'resume_queued' AND delivery_id IN (
    SELECT t.delivery_id
    FROM human_input_requests h JOIN turns t USING (turn_id)
    JOIN managed_tool_calls c USING (turn_id, model_step, position)
    WHERE h.status = 'pending' AND c.state = 'pending'
)
"""
