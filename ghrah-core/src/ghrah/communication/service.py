"""消息受理、定向队列与一次运行实例的轮次结算。"""

import json
import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass
from uuid import uuid4

from ghrah.agents.action_chain import ActionChains
from ghrah.agents.directory import AgentRun, require_run, require_session
from ghrah.chat.actor import MAX_REPLY_BYTES, Message
from ghrah.communication.queries import TURN_VIEW, recent_turns, turn_record, validate_page
from ghrah.communication.records import (
    DeliveryClaim,
    DeliveryState,
    DeliveryTarget,
    MessageBatchReceipt,
    MessageKind,
    MessageReceipt,
    RoomAddress,
    TurnRecord,
)
from ghrah.communication.submission import InputError, Submission
from ghrah.errors import CoreError
from ghrah.persistence.database import transaction
from ghrah.validation import encoded_size, identifier


@dataclass(frozen=True, slots=True)
class _Sender:
    sender_id: str
    session_id: str | None

    @property
    def is_agent(self) -> bool:
        return self.session_id is not None


class MessageService:
    """由 Core 独占写入消息、接收进度与回复。"""

    def __init__(self, db: sqlite3.Connection) -> None:
        self._db, self.action_chains = db, ActionChains(db)

    def accept_external(
        self, sender_id: str, agent_id: str, session_id: str, submission: Submission
    ) -> MessageReceipt:
        """受理来自宿主已验证身份的外部请求。"""
        receipt = self.accept_external_many(
            sender_id, (DeliveryTarget(agent_id, session_id),), submission
        )
        return MessageReceipt(receipt.turns[0], receipt.created)

    def accept_external_many(
        self,
        sender_id: str,
        targets: Sequence[DeliveryTarget],
        submission: Submission,
        *,
        room: RoomAddress | None = None,
        allow_new: bool = True,
    ) -> MessageBatchReceipt:
        """原子受理一个外部请求及宿主核定的全部接收会话。"""
        identifier(sender_id, "外部发送者标识")
        with transaction(self._db):
            return self._accept(
                _Sender(sender_id, None),
                tuple(targets),
                submission,
                MessageKind.REQUEST,
                room,
                allow_new=allow_new,
            )

    def send(
        self,
        run: AgentRun,
        sender_session: str,
        agent_id: str,
        session_id: str,
        submission: Submission,
        *,
        kind: MessageKind = MessageKind.REQUEST,
    ) -> MessageReceipt:
        """由当前 Agent 实例向另一会话发送请求或通知。"""
        receipt = self.send_many(
            run, sender_session, (DeliveryTarget(agent_id, session_id),), submission, kind=kind
        )
        return MessageReceipt(receipt.turns[0], receipt.created)

    def send_many(
        self,
        run: AgentRun,
        sender_session: str,
        targets: Sequence[DeliveryTarget],
        submission: Submission,
        *,
        kind: MessageKind = MessageKind.REQUEST,
    ) -> MessageBatchReceipt:
        """由当前 Agent 原子地向多个会话发送同一请求或通知。"""
        if kind not in (MessageKind.REQUEST, MessageKind.NOTIFICATION):
            raise CoreError("INVALID_ARGUMENT", "只可发送请求或通知")
        with transaction(self._db) as db:
            require_run(db, run)
            require_session(db, run.agent_id, sender_session)
            return self._accept(
                _Sender(run.agent_id, sender_session), tuple(targets), submission, kind
            )

    def _accept(
        self,
        sender: _Sender,
        targets: tuple[DeliveryTarget, ...],
        submission: Submission,
        kind: MessageKind,
        room: RoomAddress | None = None,
        *,
        allow_new: bool = True,
    ) -> MessageBatchReceipt:
        if submission.blocks and room is None:
            raise InputError("INVALID_ARGUMENT", "内容块需要 Room 作用域")
        if not targets or len(set(targets)) != len(targets):
            raise InputError("INVALID_ARGUMENT", "接收会话不能为空或重复")
        previous = self._db.execute(
            TURN_VIEW
            + """
            WHERE m.sender_is_agent = ? AND m.sender_id = ? AND m.client_request_id = ?
            ORDER BY d.sequence
            """,
            (sender.is_agent, sender.sender_id, submission.client_request_id),
        ).fetchall()
        if previous:
            turns = tuple(turn_record(row) for row in previous)
            message = turns[0].message
            accepted_targets = tuple(
                DeliveryTarget(turn.delivery.agent_id, turn.delivery.session_id) for turn in turns
            )
            original = (
                accepted_targets,
                message.sender_session_id,
                message.text,
                message.kind,
                message.room,
                message.blocks,
            )
            if original != (
                targets,
                sender.session_id,
                submission.text,
                kind,
                room,
                submission.blocks,
            ):
                raise InputError("IDEMPOTENCY_CONFLICT", "该请求编号已用于另一条消息")
            return MessageBatchReceipt(turns, False)
        if not allow_new:
            raise InputError("ROOM_READ_ONLY", "该接收者当前无法接收 Room 新消息")
        for target in targets:
            require_session(self._db, target.agent_id, target.session_id)
        message_id = uuid4().hex
        self._db.execute(
            """
            INSERT INTO messages (message_id, sender_id, sender_is_agent, sender_session_id,
                                  client_request_id, text, kind, project_id, room_id, blocks)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                message_id,
                sender.sender_id,
                sender.is_agent,
                sender.session_id,
                submission.client_request_id,
                submission.text,
                kind,
                room.project_id if room else None,
                room.room_id if room else None,
                json.dumps([block.wire() for block in submission.blocks], ensure_ascii=False),
            ),
        )
        for target in targets:
            delivery_id = uuid4().hex
            self._db.execute(
                """
                INSERT INTO deliveries
                    (delivery_id, message_id, agent_id, session_id, state, submitted_at)
                VALUES (?, ?, ?, ?, 'pending', strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
                """,
                (delivery_id, message_id, target.agent_id, target.session_id),
            )
            self._db.execute("INSERT INTO turns VALUES (?, ?)", (uuid4().hex, delivery_id))
        rows = self._db.execute(
            TURN_VIEW + " WHERE d.message_id = ? ORDER BY d.sequence", (message_id,)
        )
        return MessageBatchReceipt(tuple(turn_record(row) for row in rows), True)

    def room_turns(
        self, room: RoomAddress, *, before: int | None = None, limit: int = 20
    ) -> tuple[TurnRecord, ...]:
        """从最新向前读取 Room 的真实投递，游标排除已见记录。"""
        return recent_turns(self._db, room, before, limit)

    def turn(self, agent_id: str, turn_id: str) -> TurnRecord:
        """读取指定接收 Agent 的轮次，离线时也可查询。"""
        row = self._db.execute(
            TURN_VIEW + " WHERE d.agent_id = ? AND t.turn_id = ?", (agent_id, turn_id)
        ).fetchone()
        if row is None:
            raise CoreError("TURN_NOT_FOUND", "Agent 的消息轮次不存在")
        return turn_record(row)

    def session_turns(
        self, target: DeliveryTarget, room: RoomAddress | None, *, before: int | None, limit: int
    ) -> tuple[TurnRecord, ...]:
        """按持久顺序读取会话的一页，限定在指定 Room 或独立会话内。"""
        require_session(self._db, target.agent_id, target.session_id)
        return recent_turns(self._db, room, before, limit, target=target)

    def mailbox(
        self, agent_id: str, session_id: str, *, after: int = 0, limit: int = 30
    ) -> tuple[TurnRecord, ...]:
        """按受理顺序读取指定会话收到的消息。"""
        require_session(self._db, agent_id, session_id)
        validate_page(after, limit)
        rows = self._db.execute(
            TURN_VIEW
            + """
            WHERE d.agent_id = ? AND d.session_id = ? AND d.sequence > ?
            ORDER BY d.sequence LIMIT ?
        """,
            (agent_id, session_id, after, limit),
        )
        return tuple(turn_record(row) for row in rows)

    def sent(
        self, agent_id: str, session_id: str, *, after: int = 0, limit: int = 30
    ) -> tuple[TurnRecord, ...]:
        """读取 Agent 发出的请求、通知及关联回复。"""
        require_session(self._db, agent_id, session_id)
        validate_page(after, limit)
        rows = self._db.execute(
            TURN_VIEW
            + """
            WHERE m.sender_is_agent = 1 AND m.sender_id = ? AND m.sender_session_id = ?
                AND d.sequence > ?
            ORDER BY d.sequence LIMIT ?
        """,
            (agent_id, session_id, after, limit),
        )
        return tuple(turn_record(row) for row in rows)

    def claim(self, run: AgentRun) -> DeliveryClaim | None:
        """按 Agent 的受理顺序领取下一个投递。"""
        with transaction(self._db) as db:
            require_run(db, run)
            row = db.execute(
                """
                SELECT t.turn_id, d.delivery_id FROM deliveries d
                JOIN turns t ON t.delivery_id = d.delivery_id
                WHERE d.agent_id = ? AND d.state = 'pending' AND NOT EXISTS (
                    SELECT 1 FROM deliveries WHERE agent_id = ? AND state = 'processing'
                )
                ORDER BY d.sequence LIMIT 1
            """,
                (run.agent_id, run.agent_id),
            ).fetchone()
            if row is None:
                return None
            db.execute(
                """
                UPDATE deliveries SET state = 'processing', instance_id = ?,
                    started_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now') WHERE delivery_id = ?
            """,
                (run.instance_id, row["delivery_id"]),
            )
            claim = DeliveryClaim(run, self.turn(run.agent_id, row["turn_id"]))
            self.action_chains.begin(claim)
            return claim

    def processing_claim(self, run: AgentRun) -> DeliveryClaim | None:
        """返回本次实例仍在处理的投递。"""
        turn_id = self.processing_turn_id(run)
        return DeliveryClaim(run, self.turn(run.agent_id, turn_id)) if turn_id else None

    def processing_turn_id(self, run: AgentRun) -> str | None:
        """读取当前实例正在处理的轮次标识。"""
        scope = self.processing_turn_scope(run)
        return scope[0] if scope else None

    def processing_turn_scope(self, run: AgentRun) -> tuple[str, str] | None:
        """从同一个投递读取当前实例的轮次和会话标识。"""
        require_run(self._db, run)
        row = self._db.execute(
            """SELECT t.turn_id, d.session_id FROM deliveries d JOIN turns t USING (delivery_id)
               WHERE d.agent_id = ? AND d.instance_id = ? AND d.state = 'processing'""",
            (run.agent_id, run.instance_id),
        ).fetchone()
        return (row[0], row[1]) if row else None

    def require_claim(self, claim: DeliveryClaim) -> TurnRecord:
        """检查轮次仍由这次运行领取，供工具执行和结算共同使用。"""
        require_run(self._db, claim.run)
        turn = self.turn(claim.run.agent_id, claim.turn.turn_id)
        if (
            turn.delivery.state != DeliveryState.PROCESSING
            or turn.delivery.instance_id != claim.run.instance_id
        ):
            raise CoreError("STALE_DELIVERY", "消息投递已失去执行或结算资格")
        return turn

    def context(self, claim: DeliveryClaim) -> tuple[Message, ...]:
        """读取同会话在本轮之前最近完成的请求和回复。"""
        turn = self.require_claim(claim)
        rows = self._db.execute(
            TURN_VIEW
            + """
            WHERE d.agent_id = ? AND d.session_id = ? AND d.sequence < ?
                AND d.state = 'completed' AND r.message_id IS NOT NULL
            ORDER BY d.sequence DESC LIMIT 16
        """,
            (turn.delivery.agent_id, turn.delivery.session_id, turn.delivery.sequence),
        ).fetchall()
        return tuple(
            message
            for row in reversed(rows)
            for message in (
                turn_record(row).message.prompt(),
                Message("assistant", row["reply_text"]),
            )
        )

    def complete(self, claim: DeliveryClaim, reply: str | None = None) -> TurnRecord:
        """原子提交请求回复和完成状态，通知只提交完成状态。"""
        with transaction(self._db) as db:
            turn = self.require_claim(claim)
            reply_id = None
            if turn.message.kind == MessageKind.REQUEST:
                _validate_reply(reply)
                reply_id = uuid4().hex
                db.execute(
                    """
                    INSERT INTO messages (message_id, sender_id, sender_is_agent, sender_session_id,
                                          text, kind, reply_to)
                    VALUES (?, ?, 1, ?, ?, 'response', ?)
                """,
                    (
                        reply_id,
                        claim.run.agent_id,
                        turn.delivery.session_id,
                        reply,
                        turn.message.message_id,
                    ),
                )
            elif reply is not None:
                raise CoreError("INVALID_ARGUMENT", "通知无需回复")
            db.execute(
                "UPDATE deliveries SET state = 'completed', reply_message_id = ?, "
                "finished_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now') "
                "WHERE delivery_id = ?",
                (reply_id, turn.delivery.delivery_id),
            )
            return self.turn(claim.run.agent_id, turn.turn_id)

    def fail(self, claim: DeliveryClaim, error: str) -> TurnRecord:
        """以明确的错误结算当前领取，不生成回复。"""
        identifier(error, "轮次错误码")
        with transaction(self._db) as db:
            turn = self.require_claim(claim)
            db.execute(
                """
                UPDATE deliveries SET state = 'failed', error = ?,
                    finished_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now') WHERE delivery_id = ?
            """,
                (error, turn.delivery.delivery_id),
            )
            return self.turn(claim.run.agent_id, turn.turn_id)

    def abort(self, agent_id: str, turn_id: str) -> TurnRecord:
        """终止排队或领取的轮次，已结算的事实保留原样。"""
        with transaction(self._db) as db:
            turn = self.turn(agent_id, turn_id)
            db.execute(
                """
                UPDATE deliveries SET state = 'interrupted', error = 'TURN_ABORTED',
                    finished_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                WHERE delivery_id = ? AND state IN ('pending', 'processing')
            """,
                (turn.delivery.delivery_id,),
            )
            return self.turn(agent_id, turn_id)


def _validate_reply(reply: str | None) -> None:
    if not isinstance(reply, str) or not reply.strip():
        raise CoreError("EMPTY_REPLY", "请求须有回复文本")
    try:
        size = encoded_size(reply)
    except UnicodeError as exc:
        raise CoreError("INVALID_REPLY", "回复编码无效") from exc
    if size > MAX_REPLY_BYTES:
        raise CoreError("REPLY_TOO_LARGE", "回复超过允许大小")
