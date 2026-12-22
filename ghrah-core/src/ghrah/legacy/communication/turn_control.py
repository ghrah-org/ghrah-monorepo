"""分支轮次的控制请求、持久检查点与续跑校验。"""

import json
import sqlite3
from typing import Literal

from ghrah.legacy.agents.entity.turn_state import ExecutionCheckpoint
from ghrah.legacy.agents.service.directory import require_run
from ghrah.legacy.communication.queries import read_turn
from ghrah.legacy.communication.records import (
    DeliveryClaim,
    DeliveryState,
    TurnControlCommand,
    TurnRecord,
)
from ghrah.legacy.errors import CoreError
from ghrah.legacy.persistence.database import transaction
from ghrah.legacy.validation import identifier

type ControlAction = Literal["soft", "hard", "resume", "abort"]
TERMINAL = {DeliveryState.COMPLETED, DeliveryState.FAILED, DeliveryState.INTERRUPTED}
WAITING_HUMAN_INPUT = "WAITING_HUMAN_INPUT"


def require_claim(db: sqlite3.Connection, claim: DeliveryClaim) -> TurnRecord:
    """确认实例、原投递、分支和代次仍持有同一执行权。"""
    require_run(db, claim.run)
    turn = read_turn(db, claim.run.agent_id, claim.turn.turn_id)
    delivery, original = turn.delivery, claim.turn.delivery
    if (
        delivery.state != DeliveryState.PROCESSING
        or delivery.instance_id != claim.run.instance_id
        or delivery.delivery_id != original.delivery_id
        or delivery.branch_id != original.branch_id
        or delivery.execution_generation != original.execution_generation
    ):
        raise CoreError("STALE_DELIVERY", "消息投递已失去执行或结算资格")
    return turn


def require_head(db: sqlite3.Connection, branch_id: str, expected: str | None) -> None:
    """在提交事务中比较最后一次观察到的分支头。"""
    if (
        expected is not None
        and db.execute(
            "SELECT head_node_id FROM action_chain_branches WHERE branch_id = ?", (branch_id,)
        ).fetchone()[0]
        != expected
    ):
        raise CoreError("BRANCH_HEAD_CONFLICT", "当前分支头已改变")


def resume_checkpoint(db: sqlite3.Connection, turn: TurnRecord) -> tuple[str, str]:
    """同时核验检查点内容、所属代次和该次暂停的分支头。"""
    delivery = turn.delivery
    row = db.execute(
        "SELECT head_node_id, checkpoint FROM turn_pauses WHERE delivery_id = ? AND generation = ?",
        (delivery.delivery_id, delivery.execution_generation),
    ).fetchone()
    if row is None or row["head_node_id"] is None:
        raise CoreError("CHECKPOINT_UNAVAILABLE", "轮次缺少可续跑检查点")
    require_head(db, delivery.branch_id, row["head_node_id"])
    checkpoint = ExecutionCheckpoint.decode(row["checkpoint"])
    if delivery.error == WAITING_HUMAN_INPUT and not checkpoint.waiting_id:
        raise CoreError("CHECKPOINT_UNAVAILABLE", "缺少原等待身份")
    if (
        checkpoint.waiting_id
        and db.execute(
            """SELECT 1 FROM human_input_requests h
        JOIN managed_tool_calls c USING(turn_id,model_step,position)
        WHERE h.request_id=? AND h.turn_id=? AND h.model_step=? AND c.state='pending'
            AND h.status!='orphaned'""",
            (checkpoint.waiting_id, turn.turn_id, checkpoint.iterations),
        ).fetchone()
        is None
    ):
        raise CoreError("CHECKPOINT_UNAVAILABLE", "原等待和迭代位置不符")
    return row["head_node_id"], row["checkpoint"]


def hold_paused(db: sqlite3.Connection, turn: TurnRecord, reason: str | None) -> None:
    """撤下继续预约或结束本次执行，保留分支队首和阻塞原因。"""
    db.execute(
        "UPDATE deliveries SET state = 'paused', error = ? WHERE delivery_id = ?",
        (reason, turn.delivery.delivery_id),
    )


def interrupt(db: sqlite3.Connection, turn: TurnRecord) -> TurnRecord:
    """结算目标轮次并释放队首，已结算的轮次保持原回执。"""
    db.execute(
        "UPDATE human_input_requests SET status = 'cancelled' "
        "WHERE turn_id = ? AND status = 'pending'",
        (turn.turn_id,),
    )
    db.execute(
        """UPDATE deliveries SET state = 'interrupted', error = 'TURN_ABORTED',
                  finished_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
           WHERE delivery_id = ?
             AND state IN ('pending', 'processing', 'paused', 'resume_queued')""",
        (turn.delivery.delivery_id,),
    )
    return read_turn(db, turn.delivery.agent_id, turn.turn_id)


def save_checkpoint(
    db: sqlite3.Connection, turn: TurnRecord, head: str, payload: str, reason: str | None
) -> None:
    """在持有写事务时保存当前领取的续点并保留原分支队首。"""
    delivery = turn.delivery
    require_head(db, delivery.branch_id, head)
    db.execute(
        """INSERT INTO turn_pauses (delivery_id, generation, mode, head_node_id, checkpoint)
           VALUES (?, ?, ?, ?, ?)
           ON CONFLICT (delivery_id, generation) DO UPDATE SET
               head_node_id = excluded.head_node_id, checkpoint = excluded.checkpoint""",
        (
            delivery.delivery_id,
            delivery.execution_generation,
            delivery.pause_mode or "hard",
            head,
            payload,
        ),
    )
    hold_paused(db, turn, reason)


class TurnControl:
    """由 Core 原子保存操作意图、检查点及用于重放的控制请求。"""

    def __init__(self, db: sqlite3.Connection) -> None:
        self._db = db

    def request(
        self, agent_id: str, command: TurnControlCommand, action: ControlAction
    ) -> tuple[TurnRecord, bool]:
        """登记同一目标的操作，重放返回当前持久事实且不会再次应用操作。"""
        identifier(command.request_id, "轮次控制请求标识")
        if type(command.generation) is not int or command.generation < 0:
            raise CoreError("INVALID_ARGUMENT", "轮次领取代次无效")
        signature = json.dumps([action, command.generation, command.instance_id])
        with transaction(self._db) as db:
            turn = read_turn(db, agent_id, command.turn_id)
            delivery = turn.delivery
            if (
                delivery.branch_id != command.branch_id
                or delivery.delivery_id != command.delivery_id
            ):
                raise CoreError("TURN_NOT_FOUND", "分支没有指定轮次和投递")
            previous = db.execute(
                "SELECT signature FROM turn_control_requests "
                "WHERE delivery_id = ? AND request_id = ?",
                (command.delivery_id, command.request_id),
            ).fetchone()
            if previous is not None:
                if previous["signature"] != signature:
                    raise CoreError("IDEMPOTENCY_CONFLICT", "轮次控制请求编号已用于不同操作")
                return turn, False
            if delivery.execution_generation != command.generation or (
                action != "resume" and delivery.instance_id != command.instance_id
            ):
                raise CoreError("STALE_DELIVERY", "轮次控制目标的实例或代次已改变")
            changed = self._apply(turn, action)
            db.execute(
                "INSERT INTO turn_control_requests VALUES (?, ?, ?)",
                (command.delivery_id, command.request_id, signature),
            )
            return read_turn(db, agent_id, command.turn_id), changed

    def _apply(self, turn: TurnRecord, action: ControlAction) -> bool:
        delivery = turn.delivery
        if delivery.state in TERMINAL:
            return False
        if action == "abort":
            interrupt(self._db, turn)
            return True
        if action == "resume":
            if delivery.state == DeliveryState.RESUME_QUEUED:
                return False
            if delivery.state != DeliveryState.PAUSED:
                raise CoreError("TURN_NOT_PAUSED", "只能继续已暂停的轮次")
            if delivery.error == WAITING_HUMAN_INPUT:
                raise CoreError(WAITING_HUMAN_INPUT, "原轮次正在等待用户答复")
            try:
                resume_checkpoint(self._db, turn)
            except CoreError as exc:
                hold_paused(self._db, turn, exc.code)
                return True
            self._db.execute(
                "UPDATE deliveries SET state = 'resume_queued', error = NULL WHERE delivery_id = ?",
                (delivery.delivery_id,),
            )
            return True
        if delivery.state == DeliveryState.PAUSED and delivery.error == WAITING_HUMAN_INPUT:
            return (
                self._db.execute(
                    """UPDATE turn_pauses SET held=1,mode=?
                WHERE delivery_id=? AND generation=? AND held=0""",
                    (action, delivery.delivery_id, delivery.execution_generation),
                ).rowcount
                == 1
            )
        if delivery.state != DeliveryState.PROCESSING:
            return False
        if delivery.pause_mode in (action, "hard"):
            return False
        self._db.execute(
            """INSERT INTO turn_pauses (delivery_id, generation, mode) VALUES (?, ?, ?)
               ON CONFLICT (delivery_id, generation) DO UPDATE SET mode = excluded.mode""",
            (delivery.delivery_id, delivery.execution_generation, action),
        )
        return True

    def suspend(
        self,
        claim: DeliveryClaim,
        head: str,
        checkpoint: ExecutionCheckpoint,
        *,
        reason: str | None = None,
    ) -> TurnRecord:
        """保存检查点、释放执行权并保留原投递的队首位置。"""
        payload = checkpoint.encode()
        with transaction(self._db) as db:
            turn = require_claim(db, claim)
            delivery = turn.delivery
            if delivery.pause_mode is None and (claim.checkpoint is None or reason is None):
                raise CoreError("TURN_NOT_PAUSING", "轮次没有有效暂停意图")
            save_checkpoint(db, turn, head, payload, reason)
            return read_turn(db, delivery.agent_id, turn.turn_id)
