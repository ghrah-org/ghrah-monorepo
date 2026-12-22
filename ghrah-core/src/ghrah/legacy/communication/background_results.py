"""受信宿主凭原工具任务回执，把后续结果投递回原分支。"""

import json
import sqlite3
from uuid import uuid4

from ghrah.legacy.agents.entity.managed_effects import ManagedCallAddress
from ghrah.legacy.communication.acceptance import MessageAcceptance, Sender
from ghrah.legacy.communication.queries import read_delivery, read_turn
from ghrah.legacy.communication.records import BranchTarget, MessageKind, MessageReceipt
from ghrah.legacy.communication.room_history import link_message
from ghrah.legacy.communication.submission import Submission
from ghrah.legacy.errors import CoreError
from ghrah.legacy.persistence.database import transaction
from ghrah.legacy.validation import identifier, text_value


class BackgroundResults:
    """结果通知只引用已采用的任务凭据，不取得原调用的继续执行权。"""

    def __init__(self, db: sqlite3.Connection, acceptance: MessageAcceptance) -> None:
        self._db = db
        self._acceptance = acceptance

    def deliver(
        self,
        source: ManagedCallAddress,
        task_id: str,
        result_ref: str,
        text: str,
        *,
        purpose: str = "task",
    ) -> MessageReceipt:
        """按原调用和稳定结果引用去重，目标和 Room 由原投递固定。"""
        identifier(task_id, "后台任务标识")
        text_value(result_ref, "后台结果引用", max_length=1024)
        ManagedCallAddress.decode(source.wire())
        key = (source.turn_id, source.model_step, source.position)
        with transaction(self._db) as db:
            turn = read_turn(db, source.agent_id, source.turn_id)
            room = turn.message.room
            row = db.execute(
                """SELECT c.result FROM managed_tool_calls c
                JOIN agent_events start ON start.turn_id=c.turn_id AND start.call_id=c.call_id
                JOIN agent_events done ON done.turn_id=c.turn_id AND done.call_id=c.call_id
                WHERE c.turn_id=? AND c.model_step=? AND c.position=? AND c.binding_id=?
                  AND c.error_code IS NULL AND c.effect_state!='unknown'
                  AND start.kind='tool_requested' AND done.kind='tool_returned'
                  AND start.instance_id=? AND start.execution_generation=? AND start.branch_id=?
                  AND start.delivery_id=? AND start.agent_id=?""",
                (
                    *key,
                    source.binding_id,
                    source.instance_id,
                    source.generation,
                    source.branch_id,
                    source.delivery_id,
                    source.agent_id,
                ),
            ).fetchone()
            ticket = json.loads(row[0]) if row else None
            if (
                not isinstance(ticket, dict)
                or ticket.get("task_id") != task_id
                or (room.room_id if room else None) != source.room_id
            ):
                raise CoreError("STALE_TOOL_CALL", "任务凭据与原调用不符")
            previous = db.execute(
                """SELECT delivery_id FROM background_results
                WHERE turn_id=? AND model_step=? AND position=? AND result_ref=?""",
                (*key, result_ref),
            ).fetchone()
            if previous:
                item = read_delivery(db, source.agent_id, previous[0])
                if (item.message.text, item.delivery.purpose) != (text, purpose):
                    raise CoreError("IDEMPOTENCY_CONFLICT", "后台结果引用已用于其他内容")
                return MessageReceipt(item, False)
            receipt = self._acceptance.accept(
                Sender(source.agent_id, source.branch_id, source.turn_id),
                (BranchTarget(source.agent_id, source.branch_id),),
                Submission(uuid4().hex, text, purpose=purpose),
                MessageKind.NOTIFICATION,
                room=room,
            )
            (item,) = link_message(db, receipt, room).deliveries
            db.execute(
                "INSERT INTO background_results VALUES(?,?,?,?,?,?)",
                (*key, task_id, result_ref, item.delivery.delivery_id),
            )
            return MessageReceipt(
                read_delivery(db, source.agent_id, item.delivery.delivery_id), True
            )
