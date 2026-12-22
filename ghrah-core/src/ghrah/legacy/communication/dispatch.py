"""统一领取事务使用的分支队首、槽位和独占准入。"""

import json
import sqlite3
from uuid import uuid4

from ghrah.legacy.agents.entity.branch_compaction_queue import BranchCompactionLease
from ghrah.legacy.agents.entity.branch_configuration import BranchConfiguration
from ghrah.legacy.agents.entity.directory import AgentRun
from ghrah.legacy.agents.entity.execution_policy import MAX_TURN_SLOTS, SlotLimits
from ghrah.legacy.agents.entity.turn_contracts import (
    BranchAdmission,
    ModelCandidate,
    TurnAdmission,
    TurnToolPolicy,
)
from ghrah.legacy.agents.entity.turn_state import ExecutionCheckpoint
from ghrah.legacy.agents.service.action_chain import ActionChains
from ghrah.legacy.agents.service.branch_compaction_queue import claim_branch_compaction
from ghrah.legacy.agents.service.directory import require_run
from ghrah.legacy.agents.service.execution_policy import read_slot_policy
from ghrah.legacy.agents.service.turn_tool_policies import TurnToolPolicies
from ghrah.legacy.chat.actor import Message
from ghrah.legacy.communication.queries import read_delivery, read_turn, turn_has_attachments
from ghrah.legacy.communication.records import (
    DeliveryClaim,
    DeliveryRecord,
    DeliveryState,
    DeliveryView,
    TurnRecord,
)
from ghrah.legacy.communication.turn_control import hold_paused, resume_checkpoint
from ghrah.legacy.errors import CoreError
from ghrah.legacy.persistence.database import transaction

_ACTIVE = """SELECT delivery_id, execution_generation, branch_id, exclusive
             FROM deliveries WHERE agent_id = ? AND state = 'processing'"""
_HEAD = """
    SELECT d.delivery_id, d.sequence FROM deliveries d
    WHERE d.agent_id = ? AND d.target_turn_id IS NULL AND d.state IN ('pending', 'resume_queued')
    AND d.branch_id NOT IN (SELECT value FROM json_each(?))
    AND NOT EXISTS (
        SELECT 1 FROM deliveries prior WHERE prior.branch_id = d.branch_id
        AND prior.target_turn_id IS NULL AND prior.sequence < d.sequence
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
    policies: TurnToolPolicies,
    run: AgentRun,
    slots: int | SlotLimits,
    admission: TurnAdmission | BranchAdmission,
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
        if active >= capacity or exclusive:
            return None
        candidates = (run.agent_id, json.dumps(branches))
        while True:
            row, job = _heads(db, candidates, branch_jobs=branch_jobs)
            if job is not None and _job_precedes(row, job):
                claimed = claim_branch_compaction(db, chains, run, job)
                if claimed is not None:
                    return claimed
                continue
            if row is None:
                return None
            turn = read_delivery(db, run.agent_id, row["delivery_id"])
            head, checkpoint = None, None
            if turn.delivery.state == DeliveryState.RESUME_QUEUED:
                assert isinstance(turn, TurnRecord)
                try:
                    head, checkpoint = resume_checkpoint(db, turn)
                except CoreError as exc:
                    hold_paused(db, turn, exc.code)
                    continue
            policy = _admission(db, chains, policies, turn, checkpoint, admission)
            if active and policy.exclusive:
                return None
            return _claim(
                db,
                chains,
                policies,
                run,
                turn,
                head,
                checkpoint,
                policy,
            )


def scheduling_status(
    db: sqlite3.Connection,
    chains: ActionChains,
    policies: TurnToolPolicies,
    run: AgentRun,
    slots: SlotLimits,
    admission: TurnAdmission | BranchAdmission,
    local_deliveries: tuple[DeliveryRecord, ...],
    local_compactions: tuple[BranchCompactionLease, ...] = (),
) -> tuple[int, str | None]:
    """从领取状态投影有效占用数与当前队列的阻塞原因。"""
    require_run(db, run)
    active, exclusive, branches = _occupancy(db, run, (), local_deliveries, local_compactions)
    row, job = _heads(db, (run.agent_id, json.dumps(branches)), branch_jobs=True)
    capacity = _capacity(db, run, slots)
    if job is not None and _job_precedes(row, job):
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
        turn = read_delivery(db, run.agent_id, row["delivery_id"])
        checkpoint = None
        if turn.delivery.state == DeliveryState.RESUME_QUEUED:
            assert isinstance(turn, TurnRecord)
            try:
                _, checkpoint = resume_checkpoint(db, turn)
            except CoreError:
                return active, None
        if _admission(db, chains, policies, turn, checkpoint, admission).exclusive:
            return active, "exclusive_wait"
    return active, None


def model_candidate(
    db: sqlite3.Connection,
    chains: ActionChains,
    policies: TurnToolPolicies,
    run: AgentRun,
    slots: SlotLimits,
    local_deliveries: tuple[DeliveryRecord, ...],
    local_compactions: tuple[BranchCompactionLease, ...],
) -> ModelCandidate | None:
    """在无需给分支写入节点时找出值得核实模型能力的候选。"""
    require_run(db, run)
    capacity = _capacity(db, run, slots)
    active, exclusive, branches = _occupancy(db, run, (), local_deliveries, local_compactions)
    if active >= capacity or exclusive:
        return None
    row, job = _heads(db, (run.agent_id, json.dumps(branches)), branch_jobs=True)
    if row is None or (job is not None and _job_precedes(row, job)):
        return None
    turn = read_delivery(db, run.agent_id, row["delivery_id"])
    if turn.delivery.state != DeliveryState.PENDING:
        return None
    configuration = _candidate_configuration(chains, turn, resume=False)
    if configuration is None or not policies.has_tools(run.agent_id, configuration):
        return None
    return ModelCandidate(
        turn.delivery.delivery_id, configuration.model_endpoint, configuration.model_options.tools
    )


def _heads(
    db: sqlite3.Connection, candidates: tuple[str, str], *, branch_jobs: bool
) -> tuple[sqlite3.Row | None, sqlite3.Row | None]:
    return (
        db.execute(_HEAD, candidates).fetchone(),
        db.execute(_BRANCH_JOB, candidates).fetchone() if branch_jobs else None,
    )


def _job_precedes(row: sqlite3.Row | None, job: sqlite3.Row) -> bool:
    return row is None or job["after_delivery"] < row["sequence"]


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


def _candidate_configuration(
    chains: ActionChains, turn: DeliveryView, *, resume: bool
) -> BranchConfiguration | None:
    try:
        return chains.admission_configuration(turn, resume=resume)
    except CoreError as exc:
        if exc.code != "BRANCH_CONFIGURATION_UNAVAILABLE":
            raise
        return None


def _admission(
    db: sqlite3.Connection,
    chains: ActionChains,
    policies: TurnToolPolicies,
    turn: DeliveryView,
    checkpoint: str | None,
    admission: TurnAdmission | BranchAdmission,
) -> TurnToolPolicy:
    resume = checkpoint is not None
    if resume:
        assert isinstance(turn, TurnRecord)
        original = policies.read(turn.turn_id, chains.claimed_configuration(turn))
        if original is not None:
            return original
    configuration = _candidate_configuration(chains, turn, resume=resume)
    if configuration is None:
        return TurnToolPolicy(
            mode="text_only", endpoint=None, exclusive=True, reason="configuration_unavailable"
        )
    forced = admission if isinstance(admission, TurnAdmission) else None
    if resume:
        forced = TurnAdmission.EXCLUSIVE if turn.delivery.exclusive else TurnAdmission.SHARED
    return policies.decide(
        turn.delivery.agent_id,
        turn.delivery.delivery_id,
        configuration,
        plain=_text_only(db, turn, checkpoint),
        forced=forced,
        evidence=admission.model if isinstance(admission, BranchAdmission) and not resume else None,
        resume_turn_id=turn.turn_id if resume else None,
    )


def _text_only(db: sqlite3.Connection, turn: DeliveryView, checkpoint: str | None) -> bool:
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
    policies: TurnToolPolicies,
    run: AgentRun,
    turn: DeliveryView,
    head: str | None,
    checkpoint: str | None,
    policy: TurnToolPolicy,
) -> DeliveryClaim:
    db.execute(
        """UPDATE deliveries SET state = 'processing', instance_id = ?, error = NULL,
                  exclusive = ?, execution_generation = execution_generation + 1,
                  started_at = COALESCE(started_at, strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
           WHERE delivery_id = ?""",
        (run.instance_id, policy.exclusive, turn.delivery.delivery_id),
    )
    turn_id = turn.turn_id
    if turn.delivery.state == DeliveryState.PENDING:
        turn_id = uuid4().hex
        delivery_id = turn.delivery.delivery_id
        db.execute("INSERT INTO turns VALUES (?, ?)", (turn_id, delivery_id))
        db.execute("INSERT INTO delivery_consumptions VALUES (?, ?, 0, 0)", (delivery_id, turn_id))
    assert turn_id is not None
    turn = read_turn(db, run.agent_id, turn_id)
    if checkpoint is not None:
        snapshot = chains.claimed_configuration(turn)
        if policies.read(turn.turn_id, snapshot) is None:
            policies.record(turn.turn_id, snapshot, policy)
        resumed = DeliveryClaim(run, turn, snapshot, checkpoint, policy.endpoint_revision, policy)
        chains.step(resumed, "turn_resumed", expected_head=head)
        return resumed
    snapshot = chains.begin(turn)
    policies.record(turn.turn_id, snapshot, policy)
    return DeliveryClaim(
        run, turn, snapshot, endpoint_revision=policy.endpoint_revision, tool_policy=policy
    )
