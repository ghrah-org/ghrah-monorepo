"""统一领取事务使用的分支队首、槽位和独占准入。"""

import json
import sqlite3

from ghrah.agents.action_chain import ActionChains
from ghrah.agents.directory import AgentRun, require_run
from ghrah.agents.turn_state import ExecutionCheckpoint
from ghrah.chat.actor import Message
from ghrah.communication.queries import read_turn, turn_context
from ghrah.communication.records import DeliveryClaim, DeliveryState, TurnRecord
from ghrah.communication.turn_control import hold_paused, resume_checkpoint
from ghrah.errors import CoreError
from ghrah.persistence.database import transaction

_ACTIVE = """SELECT COUNT(*), COALESCE(MAX(exclusive), 0)
             FROM deliveries WHERE agent_id = ? AND state = 'processing'"""
_HEAD = """
    SELECT t.turn_id FROM deliveries d JOIN turns t USING (delivery_id)
    WHERE d.agent_id = ? AND d.state IN ('pending', 'resume_queued')
    AND d.branch_id NOT IN (SELECT value FROM json_each(?))
    AND NOT EXISTS (
        SELECT 1 FROM deliveries prior WHERE prior.branch_id = d.branch_id
        AND prior.sequence < d.sequence
        AND prior.state IN ('pending', 'processing', 'paused', 'resume_queued')
    ) AND NOT EXISTS (
        SELECT 1 FROM deliveries active WHERE active.branch_id = d.branch_id
        AND active.state = 'processing'
    )
    ORDER BY d.sequence LIMIT 1
"""


def claim_next(
    db: sqlite3.Connection,
    chains: ActionChains,
    run: AgentRun,
    slots: int,
    allow_shared: bool,
    local_branches: tuple[str, ...],
) -> DeliveryClaim | None:
    """领取具有运行资格的最早分支队首，并固定本次领取的配置。"""
    if type(slots) is not int or slots not in (1, 2):
        raise CoreError("INVALID_ARGUMENT", "Agent 槽位数必须为 1 或 2")
    with transaction(db):
        require_run(db, run)
        active, exclusive = db.execute(_ACTIVE, (run.agent_id,)).fetchone()
        active = max(active, len(local_branches))
        if (
            active >= slots
            or exclusive
            or db.execute(
                "SELECT 1 FROM context_requests WHERE agent_id = ? AND state = 'running'",
                (run.agent_id,),
            ).fetchone()
        ):
            return None
        candidates = (run.agent_id, json.dumps(local_branches))
        while row := db.execute(_HEAD, candidates).fetchone():
            turn = read_turn(db, run.agent_id, row["turn_id"])
            head, checkpoint = None, None
            if turn.delivery.state == DeliveryState.RESUME_QUEUED:
                try:
                    head, checkpoint = resume_checkpoint(db, turn)
                except CoreError as exc:
                    hold_paused(db, turn, exc.code)
                    continue
            shared = slots > 1 and allow_shared and _text_only(db, turn, checkpoint)
            if active and not shared:
                return None
            return _claim(db, chains, run, turn, head, checkpoint, exclusive=not shared)
    return None


def _text_only(db: sqlite3.Connection, turn: TurnRecord, checkpoint: str | None) -> bool:
    if (
        checkpoint is not None
        and db.execute(
            "SELECT 1 FROM managed_tool_calls WHERE turn_id = ? LIMIT 1", (turn.turn_id,)
        ).fetchone()
    ):
        return False
    inputs = (
        ExecutionCheckpoint.decode(checkpoint).inputs
        if checkpoint is not None
        else (*turn_context(db, turn, before_claim=True), turn.message.prompt())
    )
    return all(
        isinstance(item, Message) and all(b.type == "text" for b in item.blocks) for item in inputs
    )


def _claim(
    db: sqlite3.Connection,
    chains: ActionChains,
    run: AgentRun,
    turn: TurnRecord,
    head: str | None,
    checkpoint: str | None,
    *,
    exclusive: bool,
) -> DeliveryClaim:
    db.execute(
        """UPDATE deliveries SET state = 'processing', instance_id = ?, error = NULL,
                  exclusive = ?, execution_generation = execution_generation + 1,
                  started_at = COALESCE(started_at, strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
           WHERE delivery_id = ?""",
        (run.instance_id, exclusive, turn.delivery.delivery_id),
    )
    turn = read_turn(db, run.agent_id, turn.turn_id)
    if checkpoint is not None:
        snapshot = chains.claimed_configuration(turn)
        resumed = DeliveryClaim(run, turn, snapshot, checkpoint)
        chains.step(resumed, "turn_resumed", expected_head=head)
        return resumed
    return DeliveryClaim(run, turn, chains.begin(turn))
