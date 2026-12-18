"""在受理事务里固定发送来源和全部分支地址。"""

import json
import sqlite3
from dataclasses import dataclass
from uuid import uuid4

from ghrah_core.legacy.agents.service.retirement import require_live_agent
from ghrah_core.legacy.communication.queries import TURN_VIEW, turn_record
from ghrah_core.legacy.communication.records import (
    BranchTarget,
    MessageBatchReceipt,
    MessageKind,
)
from ghrah_core.legacy.communication.submission import InputError, Submission
from ghrah_core.legacy.errors import CoreError
from ghrah_core.legacy.persistence.branch_management_schema import require_writable_branch
from ghrah_core.legacy.validation import identifier


@dataclass(frozen=True, slots=True)
class Sender:
    """由受信宿主确认的外部身份或 Core 从领取事实派生的来源。"""

    sender_id: str
    branch_id: str | None = None
    turn_id: str | None = None

    @property
    def is_agent(self) -> bool:
        return self.branch_id is not None


def require_branch(db: sqlite3.Connection, target: BranchTarget) -> None:
    """核对接收分支属于指定 Agent。"""
    identifier(target.agent_id, "接收 Agent 标识")
    identifier(target.branch_id, "分支标识")
    row = db.execute(
        "SELECT 1 FROM action_chain_branches WHERE branch_id = ? AND agent_id = ?",
        (target.branch_id, target.agent_id),
    ).fetchone()
    if row is None:
        raise CoreError("BRANCH_NOT_FOUND", "Agent 的投递分支不存在")


class MessageAcceptance:
    """保存同一消息、分支投递、轮次与幂等回执。"""

    def __init__(self, db: sqlite3.Connection) -> None:
        self._db = db

    def accept(
        self,
        sender: Sender,
        targets: tuple[BranchTarget, ...],
        submission: Submission,
        kind: MessageKind,
        *,
        allow_new: bool = True,
    ) -> MessageBatchReceipt:
        """由调用者持有事务，回放原请求或原子受理所有分支。"""
        if kind not in (MessageKind.REQUEST, MessageKind.NOTIFICATION):
            raise CoreError("INVALID_ARGUMENT", "只可发送请求或通知")
        if not targets or any(not isinstance(t, BranchTarget) for t in targets):
            raise InputError("INVALID_ARGUMENT", "新投递需要明确的 Branch 地址")
        for target in targets:
            identifier(target.agent_id, "接收 Agent 标识")
            identifier(target.branch_id, "分支标识")
        addresses = tuple((t.agent_id, t.branch_id) for t in targets)
        if len(set(addresses)) != len(addresses):
            raise InputError("INVALID_ARGUMENT", "接收目标不能重复")
        previous = self._db.execute(
            TURN_VIEW
            + """WHERE m.sender_is_agent = ? AND m.sender_id = ? AND m.client_request_id = ?
                 ORDER BY d.sequence""",
            (sender.is_agent, sender.sender_id, submission.client_request_id),
        ).fetchall()
        if previous:
            turns = tuple(turn_record(row) for row in previous)
            message = turns[0].message
            source = (message.sender_branch_id, message.sender_turn_id)
            if (
                source != (sender.branch_id, sender.turn_id)
                or (message.text, message.kind, message.blocks)
                != (submission.text, kind, submission.blocks)
                or tuple((t.delivery.agent_id, t.delivery.branch_id) for t in turns) != addresses
            ):
                raise InputError("IDEMPOTENCY_CONFLICT", "该请求编号已用于另一条消息")
            return MessageBatchReceipt(turns, False)
        if not allow_new:
            raise InputError("TARGET_READ_ONLY", "该接收者当前无法接收新消息")
        for target in targets:
            require_branch(self._db, target)
            require_live_agent(self._db, target.agent_id)
            require_writable_branch(self._db, target.branch_id)
        if sender.is_agent:
            require_live_agent(self._db, sender.sender_id)
        return self._insert(sender, addresses, submission, kind)

    def _insert(
        self,
        sender: Sender,
        addresses: tuple[tuple[str, str], ...],
        submission: Submission,
        kind: MessageKind,
    ) -> MessageBatchReceipt:
        message_id = uuid4().hex
        self._db.execute(
            """
            INSERT INTO messages (message_id, sender_id, sender_is_agent,
                                  sender_branch_id, sender_turn_id, client_request_id,
                                  text, kind, blocks)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                message_id,
                sender.sender_id,
                sender.is_agent,
                sender.branch_id,
                sender.turn_id,
                submission.client_request_id,
                submission.text,
                kind,
                json.dumps([block.wire() for block in submission.blocks], ensure_ascii=False),
            ),
        )
        for address in addresses:
            delivery_id = uuid4().hex
            self._db.execute(
                """
                INSERT INTO deliveries
                    (delivery_id, message_id, agent_id, branch_id, state, submitted_at)
                VALUES (?, ?, ?, ?, 'pending', strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
                """,
                (delivery_id, message_id, *address),
            )
            self._db.execute("INSERT INTO turns VALUES (?, ?)", (uuid4().hex, delivery_id))
        rows = self._db.execute(
            TURN_VIEW + " WHERE d.message_id = ? ORDER BY d.sequence", (message_id,)
        )
        return MessageBatchReceipt(tuple(turn_record(row) for row in rows), True)
