"""按提交顺序保存执行事实。正文由投递、模型回执及工具账本持有。"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

from ghrah.errors import CoreError

if TYPE_CHECKING:
    from ghrah.communication.records import DeliveryClaim

type StepKind = Literal[
    "model_requested", "model_replied", "tool_requested", "tool_returned", "turn_resumed"
]

TOOL_RECEIVED = """
CREATE TRIGGER record_tool_receipt AFTER UPDATE OF state ON managed_tool_calls
WHEN NEW.state='returned' AND OLD.state='running'
BEGIN
    INSERT INTO agent_events (agent_id, branch_id, kind, base_node_id, turn_id,
        delivery_id, instance_id, execution_generation, call_id, tool_name, error_code, cause_id)
    SELECT d.agent_id, d.branch_id, 'tool_received', b.head_node_id, t.turn_id,
           d.delivery_id, d.instance_id, d.execution_generation, NEW.call_id, NEW.tool_name,
           NEW.error_code, e.event_id
    FROM turns t JOIN deliveries d USING (delivery_id)
    JOIN action_chain_branches b USING (branch_id)
    JOIN agent_events e ON e.turn_id=t.turn_id AND e.call_id=NEW.call_id
    WHERE t.turn_id=NEW.turn_id AND e.kind='tool_requested';
    SELECT CASE WHEN changes() != 1 THEN RAISE(ABORT, 'missing tool request') END;
END
"""

EVENT_SCHEMA = (
    """
    CREATE TABLE agent_events (
        position INTEGER PRIMARY KEY AUTOINCREMENT,
        event_id TEXT NOT NULL UNIQUE DEFAULT ('event-' || lower(hex(randomblob(16)))),
        batch_id TEXT NOT NULL DEFAULT (write_batch()),
        version INTEGER NOT NULL DEFAULT 1 CHECK (version = 1),
        recorded_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
        agent_id TEXT NOT NULL,
        branch_id TEXT NOT NULL,
        source_branch_id TEXT,
        kind TEXT NOT NULL,
        cause_id TEXT REFERENCES agent_events(event_id),
        base_node_id TEXT,
        node_id TEXT UNIQUE,
        delivery_id TEXT REFERENCES deliveries(delivery_id),
        turn_id TEXT REFERENCES turns(turn_id),
        instance_id TEXT REFERENCES agent_runs(instance_id),
        execution_generation INTEGER NOT NULL DEFAULT 0 CHECK (execution_generation >= 0),
        call_id TEXT,
        tool_name TEXT,
        error_code TEXT,
        CHECK (node_id IS NULL OR cause_id IS NOT NULL),
        FOREIGN KEY (agent_id, branch_id) REFERENCES action_chain_branches(agent_id, branch_id),
        FOREIGN KEY (agent_id, source_branch_id)
            REFERENCES action_chain_branches(agent_id, branch_id)
    )
    """,
    """
    CREATE TRIGGER agent_events_no_update BEFORE UPDATE ON agent_events
    BEGIN SELECT RAISE(ABORT, 'agent events are immutable'); END
    """,
    """
    CREATE TRIGGER agent_events_no_delete BEFORE DELETE ON agent_events
    BEGIN SELECT RAISE(ABORT, 'agent events are immutable'); END
    """,
    "CREATE INDEX agent_events_agent ON agent_events(agent_id, position)",
    "CREATE UNIQUE INDEX agent_events_delivery ON agent_events(delivery_id) "
    "WHERE kind='delivery_accepted'",
    """CREATE UNIQUE INDEX adopted_delivery ON agent_events(delivery_id)
       WHERE kind='message_adopted'""",
    "CREATE INDEX agent_events_turn ON agent_events(turn_id, position)",
    """CREATE UNIQUE INDEX agent_events_call ON agent_events(turn_id, kind, call_id)
       WHERE call_id IS NOT NULL AND turn_id IS NOT NULL""",
    """CREATE UNIQUE INDEX agent_events_origin ON agent_events(branch_id)
       WHERE kind = 'branch_created'""",
    """CREATE UNIQUE INDEX agent_events_end ON agent_events(turn_id)
       WHERE kind IN ('turn_completed','turn_failed','turn_interrupted')""",
    """
    CREATE VIEW turn_ends AS SELECT * FROM agent_events
    WHERE kind IN ('turn_completed','turn_failed','turn_interrupted')
    """,
    """
    CREATE TRIGGER delivery_accepted AFTER INSERT ON deliveries
    BEGIN
        INSERT INTO agent_events(agent_id, branch_id, kind, delivery_id)
        VALUES (NEW.agent_id, NEW.branch_id, 'delivery_accepted', NEW.delivery_id);
    END
    """,
    """
    CREATE TRIGGER branch_created AFTER INSERT ON action_chain_branches
    BEGIN
        INSERT INTO agent_events(agent_id, branch_id, source_branch_id, kind,
                                 base_node_id, cause_id)
        VALUES (NEW.agent_id, NEW.branch_id, NEW.source_branch_id, 'branch_created',
                NEW.head_node_id,
                (SELECT event_id FROM agent_events WHERE node_id=NEW.head_node_id));
    END
    """,
    """
    CREATE TRIGGER branch_archived AFTER UPDATE OF archived ON action_chain_branches
    WHEN NEW.archived AND NOT OLD.archived
    BEGIN
        INSERT INTO agent_events(agent_id, branch_id, kind, base_node_id, cause_id)
        VALUES (NEW.agent_id, NEW.branch_id, 'branch_archived', NEW.head_node_id,
                (SELECT event_id FROM agent_events WHERE node_id=NEW.head_node_id));
    END
    """,
    """
    CREATE TRIGGER record_state_change AFTER INSERT ON action_chain_nodes
    BEGIN
        INSERT INTO agent_events (
            event_id, agent_id, branch_id, kind, base_node_id, node_id, turn_id, delivery_id,
            instance_id, execution_generation, call_id, tool_name, error_code, cause_id
        ) VALUES (
            NEW.event_id, NEW.agent_id, NEW.branch_id, NEW.kind, NEW.parent_node_id, NEW.node_id,
            NEW.turn_id, CASE WHEN NEW.kind='message_adopted' THEN
                (SELECT delivery_id FROM delivery_consumptions WHERE turn_id=NEW.turn_id
                 ORDER BY position DESC LIMIT 1)
                ELSE (SELECT delivery_id FROM turns WHERE turn_id=NEW.turn_id) END,
            NEW.instance_id, NEW.execution_generation, NEW.call_id, NEW.tool_name, NEW.error_code,
            CASE WHEN NEW.kind IN ('model_replied', 'tool_returned') THEN
                (SELECT event_id FROM agent_events WHERE turn_id=NEW.turn_id AND call_id=NEW.call_id
                 AND kind=CASE NEW.kind WHEN 'model_replied' THEN 'model_requested'
                          ELSE 'tool_received' END)
            WHEN NEW.kind='message_adopted' THEN
                (SELECT e.event_id FROM delivery_consumptions c
                 JOIN agent_events e USING(delivery_id)
                 WHERE c.turn_id=NEW.turn_id AND e.kind=CASE WHEN c.position=0
                     THEN 'turn_started' ELSE 'delivery_accepted' END
                 ORDER BY c.position DESC LIMIT 1)
            WHEN NEW.kind='root' THEN
                (SELECT event_id FROM agent_events WHERE branch_id=NEW.branch_id
                    AND kind='branch_created')
            ELSE (SELECT event_id FROM agent_events WHERE node_id=NEW.parent_node_id) END
        );
    END
    """,
    """
    CREATE TRIGGER record_turn_state AFTER UPDATE OF state ON deliveries
    WHEN NEW.state != OLD.state
        AND NEW.state IN ('completed','failed','interrupted','paused','resume_queued')
    BEGIN
        INSERT INTO agent_events (
            agent_id, branch_id, kind, base_node_id, turn_id, delivery_id,
            instance_id, execution_generation, error_code, cause_id
        )
        SELECT NEW.agent_id, NEW.branch_id, 'turn_' || NEW.state, b.head_node_id,
               t.turn_id, NEW.delivery_id, OLD.instance_id, OLD.execution_generation, NEW.error,
               (SELECT event_id FROM agent_events WHERE turn_id=t.turn_id
                    ORDER BY position DESC LIMIT 1)
        FROM turns t JOIN action_chain_branches b ON b.branch_id=NEW.branch_id
        WHERE t.delivery_id=NEW.delivery_id;
    END
    """,
)


@dataclass(frozen=True, slots=True)
class AgentEvent:
    """仅采用事件持有新节点，其他事件以基点说明发生位置。"""

    position: int
    event_id: str
    batch_id: str
    version: int
    recorded_at: str
    agent_id: str
    branch_id: str
    source_branch_id: str | None
    kind: str
    cause_id: str | None
    base_node_id: str | None
    node_id: str | None
    delivery_id: str | None
    turn_id: str | None
    instance_id: str | None
    execution_generation: int
    call_id: str | None
    tool_name: str | None
    error_code: str | None


def branch_cutoff(db: sqlite3.Connection, branch_id: str, source: str) -> int:
    """沿引用的创建来源取最早分叉位置，防止同一头上稍后的结算泄漏给派生分支。"""
    if source == branch_id:
        return 2**63 - 1
    row = db.execute(
        """WITH RECURSIVE refs(branch_id, cutoff) AS (
               VALUES (?, 9223372036854775807)
               UNION ALL
               SELECT e.source_branch_id, e.position FROM refs r
               JOIN agent_events e USING (branch_id)
               WHERE e.kind='branch_created' AND e.source_branch_id IS NOT NULL
                   AND r.branch_id != ?
           ) SELECT cutoff FROM refs WHERE branch_id=?""",
        (branch_id, source, source),
    ).fetchone()
    if row is None:
        raise CoreError("ACTION_CHAIN_CORRUPT", "缺少分支创建来源")
    return row[0]


class AgentEvents:
    """按稳定日志位置读取一个 Agent 的事件，不沿节点父链推测请求。"""

    def __init__(self, db: sqlite3.Connection) -> None:
        self._db = db

    def history(
        self, agent_id: str, *, after: int = 0, through: int = 2**63 - 1, limit: int = 100
    ) -> tuple[AgentEvent, ...]:
        """按位置升序返回左开右闭的有界区间，可固定上界分页重读。"""
        if (
            type(after) is not int
            or type(through) is not int
            or not 0 <= after <= through < 2**63
            or type(limit) is not int
            or not 1 <= limit <= 100
        ):
            raise CoreError("INVALID_ARGUMENT", "执行事件分页范围无效")
        rows = self._db.execute(
            """SELECT * FROM agent_events WHERE agent_id=? AND position>? AND position<=?
               ORDER BY position LIMIT ?""",
            (agent_id, after, through, limit),
        )
        return tuple(AgentEvent(**row) for row in rows)

    def step_cause(
        self,
        claim: DeliveryClaim,
        kind: StepKind,
        call_id: str | None,
        tool_name: str | None,
        error_code: str | None,
        head: str,
    ) -> str:
        """核实回执所引用的原请求或实际工具调用，拒绝重复采用和跨代次回报。"""
        if kind not in (
            "model_requested",
            "model_replied",
            "tool_requested",
            "tool_returned",
            "turn_resumed",
        ):
            raise CoreError("INVALID_ARGUMENT", "无效的执行步骤")
        turn_id = claim.turn.turn_id
        if (
            call_id
            and self._db.execute(
                "SELECT 1 FROM agent_events WHERE turn_id=? AND kind=? AND call_id=?",
                (turn_id, kind, call_id),
            ).fetchone()
        ):
            raise CoreError("DUPLICATE_CALL", "该调用步骤已经提交")
        if kind in ("tool_requested", "tool_returned"):
            state = "running" if kind == "tool_requested" else "returned"
            tool = self._db.execute(
                """SELECT e.event_id FROM managed_tool_calls c JOIN agent_events e
                   ON e.node_id=c.decision_node_id AND e.turn_id=c.turn_id
                   WHERE c.turn_id=? AND c.call_id=? AND c.tool_name=? AND c.state=?
                     AND c.error_code IS ? AND e.kind='model_replied'
                     AND (c.execution_generation=? OR c.state='returned')""",
                (
                    turn_id,
                    call_id,
                    tool_name,
                    state,
                    error_code,
                    claim.turn.delivery.execution_generation,
                ),
            ).fetchone()
            if not tool:
                raise CoreError("INVALID_TOOL_SEQUENCE", "工具回执与登记调用不符")
            if kind == "tool_requested":
                return tool[0]
        if kind in ("model_replied", "tool_returned"):
            request = "tool_received" if kind == "tool_returned" else "model_requested"
            row = self._db.execute(
                """SELECT event_id FROM agent_events WHERE turn_id=? AND kind=? AND call_id=?
                   AND tool_name IS ? AND (kind='tool_received'
                       OR ((execution_generation=? OR EXISTS (
                         SELECT 1 FROM model_receipts r JOIN model_attempts a USING(call_id)
                         JOIN model_iterations i USING(request_id)
                         WHERE r.call_id=agent_events.call_id AND r.adopted=1
                           AND i.turn_id=agent_events.turn_id
                           AND a.generation=agent_events.execution_generation
                           AND a.instance_id=agent_events.instance_id
                       )) AND base_node_id=?))""",
                (
                    turn_id,
                    request,
                    call_id,
                    tool_name,
                    claim.turn.delivery.execution_generation,
                    head,
                ),
            ).fetchone()
        else:
            row = self._db.execute(
                "SELECT event_id FROM agent_events WHERE turn_id=? ORDER BY position DESC LIMIT 1",
                (turn_id,),
            ).fetchone()
        if row is None:
            raise CoreError("STALE_DELIVERY", "调用不属于当前轮次或领取代次")
        return row[0]
