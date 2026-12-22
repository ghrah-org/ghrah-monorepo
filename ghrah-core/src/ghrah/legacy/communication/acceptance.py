"""在受理事务里固定发送来源和全部分支地址。"""

import json
import sqlite3
from dataclasses import dataclass
from uuid import uuid4

from ghrah.legacy.agents.service.retirement import require_live_agent
from ghrah.legacy.communication.queries import TURN_VIEW, delivery_view, read_turn
from ghrah.legacy.communication.records import (
    BranchTarget,
    MessageBatchReceipt,
    MessageKind,
    RoomAddress,
)
from ghrah.legacy.communication.submission import InputError, Submission
from ghrah.legacy.errors import CoreError
from ghrah.legacy.persistence.branch_management_schema import require_writable_branch
from ghrah.legacy.validation import identifier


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
    """保存同一消息、分支投递与幂等回执。"""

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
        room: RoomAddress | None = None,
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
            items = tuple(delivery_view(row) for row in previous)
            message = items[0].message
            source = (message.sender_branch_id, message.sender_turn_id)
            if (
                source != (sender.branch_id, sender.turn_id)
                or (message.text, message.kind, message.blocks)
                != (submission.text, kind, submission.blocks)
                or tuple((t.delivery.agent_id, t.delivery.branch_id) for t in items) != addresses
                or any(
                    (t.delivery.purpose, t.delivery.target_turn_id)
                    != (submission.purpose, submission.target_turn_id)
                    for t in items
                )
            ):
                raise InputError("IDEMPOTENCY_CONFLICT", "该请求编号已用于另一条消息")
            return MessageBatchReceipt(message, items, False)
        if not allow_new:
            raise InputError("TARGET_READ_ONLY", "该接收者当前无法接收新消息")
        for target in targets:
            require_branch(self._db, target)
            require_live_agent(self._db, target.agent_id)
            require_writable_branch(self._db, target.branch_id)
        if sender.is_agent:
            require_live_agent(self._db, sender.sender_id)
        ended = False
        if submission.target_turn_id is not None:
            if len(targets) != 1:
                raise InputError("INVALID_ARGUMENT", "指定轮次只能投递到一个分支")
            target = targets[0]
            turn = read_turn(self._db, target.agent_id, submission.target_turn_id)
            if turn.delivery.branch_id != target.branch_id or turn.message.room != room:
                raise InputError("TURN_NOT_FOUND", "目标分支和 Room 内没有该轮次")
            ended = turn.delivery.state in ("completed", "failed", "interrupted")
        return self._insert(sender, addresses, submission, kind, ended)

    def _insert(
        self,
        sender: Sender,
        addresses: tuple[tuple[str, str], ...],
        submission: Submission,
        kind: MessageKind,
        ended: bool,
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
                    (delivery_id, message_id, agent_id, branch_id, purpose, target_turn_id,
                     state, submitted_at, error, finished_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, strftime('%Y-%m-%dT%H:%M:%fZ', 'now'), ?,
                        CASE WHEN ? THEN strftime('%Y-%m-%dT%H:%M:%fZ', 'now') END)
                """,
                (
                    delivery_id,
                    message_id,
                    *address,
                    submission.purpose,
                    submission.target_turn_id,
                    "failed" if ended else "pending",
                    "TURN_ENDED" if ended else None,
                    ended,
                ),
            )
        rows = self._db.execute(
            TURN_VIEW + " WHERE d.message_id = ? ORDER BY d.sequence", (message_id,)
        )
        items = tuple(delivery_view(row) for row in rows)
        return MessageBatchReceipt(items[0].message, items, True)
