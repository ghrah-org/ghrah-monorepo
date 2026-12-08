"""统一领取事务使用的分支队首、槽位和独占准入。"""

import json
import sqlite3

from ghrah.agents.action_chain import ActionChains
from ghrah.agents.branch_compaction_queue import BranchCompactionLease, claim_branch_compaction
from ghrah.agents.directory import AgentRun, require_run
from ghrah.agents.execution_policy import MAX_TURN_SLOTS, SlotLimits, read_slot_policy
from ghrah.agents.turn_contracts import TurnAdmission
from ghrah.agents.turn_state import ExecutionCheckpoint
from ghrah.chat.actor import Message
from ghrah.communication.queries import read_turn, turn_has_attachments
from ghrah.communication.records import DeliveryClaim, DeliveryRecord, DeliveryState, TurnRecord
from ghrah.communication.turn_control import hold_paused, resume_checkpoint
from ghrah.errors import CoreError
from ghrah.persistence.database import transaction

_ACTIVE = """SELECT delivery_id, execution_generation, branch_id, exclusive
             FROM deliveries WHERE agent_id = ? AND state = 'processing'"""
_COMPACTION = "SELECT 1 FROM context_requests WHERE agent_id = ? AND state = 'running'"
_HEAD = """
    SELECT t.turn_id, d.sequence FROM deliveries d JOIN turns t USING (delivery_id)
    WHERE d.agent_id = ? AND d.state IN ('pending', 'resume_queued')
    AND d.branch_id NOT IN (SELECT value FROM json_each(?))
    AND NOT EXISTS (
        SELECT 1 FROM deliveries prior WHERE prior.branch_id = d.branch_id
        AND prior.sequence < d.sequence
        AND prior.state IN ('pending', 'processing', 'paused', 'resume_queued')
    ) AND NOT EXISTS (
        SELECT 1 FROM deliveries active WHERE active.branch_id = d.branch_id
        AND active.state = 'processing'
    ) AND NOT EXISTS (
        SELECT 1 FROM branch_compaction_requests c WHERE c.branch_id = d.branch_id
        AND (c.state = 'running' OR (c.state = 'queued' AND d.sequence > c.after_delivery))
    )
    ORDER BY d.sequence LIMIT 1
"""
_BRANCH_JOB = """
    SELECT c.* FROM branch_compaction_requests c WHERE c.agent_id = ? AND c.state = 'queued'
    AND c.branch_id NOT IN (SELECT value FROM json_each(?))
    AND NOT EXISTS (
        SELECT 1 FROM deliveries d WHERE d.branch_id = c.branch_id
        AND (d.state IN ('processing', 'paused', 'resume_queued')
             OR (d.state = 'pending' AND d.sequence <= c.after_delivery))
    ) ORDER BY c.sequence LIMIT 1
"""


def claim_next(
    db: sqlite3.Connection,
    chains: ActionChains,
    run: AgentRun,
    slots: int | SlotLimits,
    admission: TurnAdmission,
    local_branches: tuple[str, ...],
    local_deliveries: tuple[DeliveryRecord, ...],
    *,
    branch_jobs: bool = False,
    local_compactions: tuple[BranchCompactionLease, ...] = (),
) -> DeliveryClaim | BranchCompactionLease | None:
    """领取具有运行资格的最早分支队首，并固定本次领取的配置。"""
    with transaction(db):
        require_run(db, run)
        capacity = _capacity(db, run, slots)
        active, exclusive, branches = _occupancy(
            db, run, local_branches, local_deliveries, local_compactions
        )
        if active >= capacity or exclusive or db.execute(_COMPACTION, (run.agent_id,)).fetchone():
            return None
        candidates = (run.agent_id, json.dumps(branches))
        while True:
            row = db.execute(_HEAD, candidates).fetchone()
            job = db.execute(_BRANCH_JOB, candidates).fetchone() if branch_jobs else None
            if job is not None and (row is None or job["after_delivery"] < row["sequence"]):
                claimed = claim_branch_compaction(db, chains, run, job)
                if claimed is not None:
                    return claimed
                continue
            if row is None:
                return None
            turn = read_turn(db, run.agent_id, row["turn_id"])
            head, checkpoint = None, None
            if turn.delivery.state == DeliveryState.RESUME_QUEUED:
                try:
                    head, checkpoint = resume_checkpoint(db, turn)
                except CoreError as exc:
                    hold_paused(db, turn, exc.code)
                    continue
            actual = _admission(db, turn, checkpoint, admission)
            if active and actual is TurnAdmission.EXCLUSIVE:
                return None
            return _claim(
                db, chains, run, turn, head, checkpoint, exclusive=actual is TurnAdmission.EXCLUSIVE
            )


def scheduling_status(
    db: sqlite3.Connection,
    run: AgentRun,
    slots: SlotLimits,
    admission: TurnAdmission,
    local_deliveries: tuple[DeliveryRecord, ...],
    local_compactions: tuple[BranchCompactionLease, ...] = (),
) -> tuple[int, str | None]:
    """从领取状态投影有效占用数与当前队列的阻塞原因。"""
    require_run(db, run)
    active, exclusive, branches = _occupancy(db, run, (), local_deliveries, local_compactions)
    compaction = db.execute(_COMPACTION, (run.agent_id,)).fetchone() is not None
    if compaction:
        return max(active, 1), "compaction"
    row = db.execute(_HEAD, (run.agent_id, json.dumps(branches))).fetchone()
    job = db.execute(_BRANCH_JOB, (run.agent_id, json.dumps(branches))).fetchone()
    capacity = _capacity(db, run, slots)
    if job is not None and (row is None or job["after_delivery"] < row["sequence"]):
        return active, (
            "slot_limit" if active >= capacity else "exclusive_running" if exclusive else None
        )
    if row is None:
        waiting = db.execute(
            """SELECT 1 FROM deliveries
               WHERE agent_id = ? AND state IN ('pending', 'resume_queued', 'paused') LIMIT 1""",
            (run.agent_id,),
        ).fetchone()
        queued = db.execute(
            "SELECT 1 FROM branch_compaction_requests WHERE agent_id = ? AND state = 'queued'",
            (run.agent_id,),
        ).fetchone()
        return active, "branch_head" if waiting or queued else None
    if active >= capacity:
        return active, "slot_limit"
    if exclusive:
        return active, "exclusive_running"
    if active:
        turn = read_turn(db, run.agent_id, row["turn_id"])
        checkpoint = None
        if turn.delivery.state == DeliveryState.RESUME_QUEUED:
            try:
                _, checkpoint = resume_checkpoint(db, turn)
            except CoreError:
                return active, None
        if _admission(db, turn, checkpoint, admission) is TurnAdmission.EXCLUSIVE:
            return active, "exclusive_wait"
    return active, None


def _capacity(db: sqlite3.Connection, run: AgentRun, slots: int | SlotLimits) -> int:
    if isinstance(slots, SlotLimits):
        return read_slot_policy(db, run.agent_id, slots).effective_slots
    if type(slots) is not int or not 1 <= slots <= MAX_TURN_SLOTS:
        raise CoreError("INVALID_ARGUMENT", "Agent 槽位数必须为 1 到 4")
    return slots


def _occupancy(
    db: sqlite3.Connection,
    run: AgentRun,
    local_branches: tuple[str, ...],
    local_deliveries: tuple[DeliveryRecord, ...],
    local_compactions: tuple[BranchCompactionLease, ...],
) -> tuple[int, bool, tuple[str, ...]]:
    active = {
        (delivery_id, generation): (branch_id, exclusive)
        for delivery_id, generation, branch_id, exclusive in db.execute(_ACTIVE, (run.agent_id,))
    }
    for item in local_deliveries:
        if item.agent_id == run.agent_id and item.instance_id == run.instance_id:
            active.setdefault(
                (item.delivery_id, item.execution_generation), (item.branch_id, item.exclusive)
            )
    compactions = dict(
        db.execute(
            """SELECT request_id, branch_id FROM branch_compaction_requests
           WHERE agent_id = ? AND state = 'running'""",
            (run.agent_id,),
        )
    )
    compactions.update(
        (item.request_id, item.branch_id) for item in local_compactions if item.run == run
    )
    branches = {branch_id for branch_id, _ in active.values()} | set(compactions.values())
    legacy = set(local_branches) - branches
    return (
        len(active) + len(compactions) + len(legacy),
        any(exclusive for _, exclusive in active.values()),
        tuple(sorted(branches | legacy)),
    )


def _admission(
    db: sqlite3.Connection,
    turn: TurnRecord,
    checkpoint: str | None,
    admission: TurnAdmission,
) -> TurnAdmission:
    if admission is TurnAdmission.SHARED and _text_only(db, turn, checkpoint):
        return TurnAdmission.SHARED
    return TurnAdmission.EXCLUSIVE


def _text_only(db: sqlite3.Connection, turn: TurnRecord, checkpoint: str | None) -> bool:
    if checkpoint is None:
        return not turn_has_attachments(db, turn)
    if db.execute(
        "SELECT 1 FROM managed_tool_calls WHERE turn_id = ? LIMIT 1", (turn.turn_id,)
    ).fetchone():
        return False
    inputs = ExecutionCheckpoint.decode(checkpoint).inputs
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
