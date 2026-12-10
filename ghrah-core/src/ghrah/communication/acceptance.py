"""在受理事务里固定发送来源和全部分支地址。"""

import json
import sqlite3
from dataclasses import dataclass
from uuid import uuid4

from ghrah.agents.retirement import require_live_agent
from ghrah.communication.queries import TURN_VIEW, turn_record
from ghrah.communication.records import (
    BranchTarget,
    DeliveryTarget,
    MessageBatchReceipt,
    MessageKind,
    RoomAddress,
    RoomTarget,
    TurnRecord,
)
from ghrah.communication.submission import InputError, Submission
from ghrah.errors import CoreError
from ghrah.persistence.branch_management_schema import require_writable_branch
from ghrah.validation import identifier

type MessageTarget = DeliveryTarget | BranchTarget | RoomTarget


@dataclass(frozen=True, slots=True)
class Sender:
    """由受信宿主确认的外部身份或 Core 从领取事实派生的来源。"""

    sender_id: str
    session_id: str | None = None
    branch_id: str | None = None
    turn_id: str | None = None

    @property
    def is_agent(self) -> bool:
        return self.session_id is not None


def branch_session(db: sqlite3.Connection, target: BranchTarget) -> str:
    """按稳定分支地址解析兼容会话并核对 Agent 归属。"""
    identifier(target.agent_id, "接收 Agent 标识")
    identifier(target.branch_id, "分支标识")
    row = db.execute(
        """SELECT b.session_id FROM action_chain_branches b JOIN sessions s USING (session_id)
           WHERE b.branch_id = ? AND s.agent_id = ?""",
        (target.branch_id, target.agent_id),
    ).fetchone()
    if row is None:
        raise CoreError("BRANCH_NOT_FOUND", "Agent 的投递分支不存在")
    return row["session_id"]


class MessageAcceptance:
    """保存同一消息、分支投递、轮次与幂等回执。"""

    def __init__(self, db: sqlite3.Connection) -> None:
        self._db = db

    def accept(
        self,
        sender: Sender,
        targets: tuple[MessageTarget, ...],
        submission: Submission,
        kind: MessageKind,
        room: RoomAddress | None = None,
        *,
        allow_new: bool = True,
    ) -> MessageBatchReceipt:
        """由调用者持有事务，回放原请求或原子受理所有分支。"""
        if kind not in (MessageKind.REQUEST, MessageKind.NOTIFICATION):
            raise CoreError("INVALID_ARGUMENT", "只可发送请求或通知")
        if submission.blocks and room is None:
            raise InputError("INVALID_ARGUMENT", "内容块需要 Room 作用域")
        if not targets or len(set(targets)) != len(targets):
            raise InputError("INVALID_ARGUMENT", "接收目标不能为空或重复")
        room_targets = tuple(target for target in targets if isinstance(target, RoomTarget))
        if room_targets and (room is None or len(targets) != 1):
            raise InputError("INVALID_ARGUMENT", "Room 成员地址需要单个接收目标")
        explicit = bool(room_targets and room_targets[0].explicit)
        previous = self._db.execute(
            TURN_VIEW
            + """WHERE m.sender_is_agent = ? AND m.sender_id = ? AND m.client_request_id = ?
                 ORDER BY d.sequence""",
            (sender.is_agent, sender.sender_id, submission.client_request_id),
        ).fetchall()
        if previous:
            turns = tuple(turn_record(row) for row in previous)
            message = turns[0].message
            source = (message.sender_session_id, message.sender_branch_id, message.sender_turn_id)
            if (
                source != (sender.session_id, sender.branch_id, sender.turn_id)
                or (message.text, message.kind, message.room, message.blocks)
                != (submission.text, kind, room, submission.blocks)
                or bool(previous[0]["room_explicit_target"]) != explicit
                or len(turns) != len(targets)
                or not all(self._matches(turn, target) for turn, target in zip(turns, targets))
            ):
                raise InputError("IDEMPOTENCY_CONFLICT", "该请求编号已用于另一条消息")
            return MessageBatchReceipt(turns, False)
        if not allow_new:
            code = "ROOM_READ_ONLY" if room is not None else "TARGET_READ_ONLY"
            raise InputError(code, "该接收者当前无法接收新消息")
        addresses = tuple(self._resolve(target) for target in targets)
        if len(set(addresses)) != len(addresses):
            raise InputError("INVALID_ARGUMENT", "接收目标解析到同一分支")
        for agent_id, _, branch_id in addresses:
            require_live_agent(self._db, agent_id)
            require_writable_branch(self._db, branch_id)
        if sender.is_agent:
            require_live_agent(self._db, sender.sender_id)
        return self._insert(sender, addresses, submission, kind, room, explicit)

    def _resolve(self, target: MessageTarget) -> tuple[str, str, str]:
        if isinstance(target, BranchTarget):
            return target.agent_id, branch_session(self._db, target), target.branch_id
        if isinstance(target, RoomTarget):
            if branch_session(self._db, BranchTarget(target.agent_id, target.branch_id)) != (
                target.session_id
            ):
                raise CoreError("BRANCH_NOT_FOUND", "分支不属于 Room 成员的会话")
            return target.agent_id, target.session_id, target.branch_id
        raise InputError("INVALID_ARGUMENT", "新投递需要明确的 Branch 地址")

    def _matches(self, turn: TurnRecord, target: MessageTarget) -> bool:
        delivery = turn.delivery
        if delivery.agent_id != target.agent_id:
            return False
        if isinstance(target, BranchTarget):
            return delivery.branch_id == target.branch_id
        if delivery.session_id != target.session_id:
            return False
        if isinstance(target, RoomTarget):
            return not target.explicit or delivery.branch_id == target.branch_id
        return (
            self._db.execute(
                "SELECT 1 FROM action_chain_branches WHERE branch_id = ? AND name = 'main'",
                (delivery.branch_id,),
            ).fetchone()
            is not None
        )

    def _insert(
        self,
        sender: Sender,
        addresses: tuple[tuple[str, str, str], ...],
        submission: Submission,
        kind: MessageKind,
        room: RoomAddress | None,
        explicit: bool,
    ) -> MessageBatchReceipt:
        message_id = uuid4().hex
        self._db.execute(
            """
            INSERT INTO messages (message_id, sender_id, sender_is_agent, sender_session_id,
                                  sender_branch_id, sender_turn_id, client_request_id,
                                  text, kind, project_id, room_id, blocks, room_explicit_target)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                message_id,
                sender.sender_id,
                sender.is_agent,
                sender.session_id,
                sender.branch_id,
                sender.turn_id,
                submission.client_request_id,
                submission.text,
                kind,
                room.project_id if room else None,
                room.room_id if room else None,
                json.dumps([block.wire() for block in submission.blocks], ensure_ascii=False),
                explicit,
            ),
        )
        for address in addresses:
            delivery_id = uuid4().hex
            self._db.execute(
                """
                INSERT INTO deliveries
                    (delivery_id, message_id, agent_id, session_id, branch_id, state, submitted_at)
                VALUES (?, ?, ?, ?, ?, 'pending', strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
                """,
                (delivery_id, message_id, *address),
            )
            self._db.execute("INSERT INTO turns VALUES (?, ?)", (uuid4().hex, delivery_id))
        rows = self._db.execute(
            TURN_VIEW + " WHERE d.message_id = ? ORDER BY d.sequence", (message_id,)
        )
        return MessageBatchReceipt(tuple(turn_record(row) for row in rows), True)
