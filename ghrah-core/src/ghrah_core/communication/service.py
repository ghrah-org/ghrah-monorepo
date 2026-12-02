"""消息受理、定向队列与一次运行实例的轮次结算。"""

import sqlite3
from dataclasses import dataclass
from uuid import uuid4

from ghrah_core.agents.directory import AgentRun, require_run, require_session
from ghrah_core.chat.actor import MAX_REPLY_BYTES, Message, encoded_size
from ghrah_core.communication.queries import TURN_VIEW, turn_record, validate_page
from ghrah_core.communication.records import (
    DeliveryClaim,
    DeliveryState,
    MessageKind,
    MessageReceipt,
    TurnRecord,
)
from ghrah_core.communication.submission import InputError, Submission
from ghrah_core.errors import CoreError
from ghrah_core.persistence.database import transaction
from ghrah_core.validation import identifier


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
        self._db = db

    def accept_external(
        self, sender_id: str, agent_id: str, session_id: str, submission: Submission
    ) -> MessageReceipt:
        """受理来自宿主已验证身份的外部请求。"""
        identifier(sender_id, "外部发送者标识")
        with transaction(self._db):
            return self._accept(
                _Sender(sender_id, None), agent_id, session_id, submission, MessageKind.REQUEST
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
        if kind not in (MessageKind.REQUEST, MessageKind.NOTIFICATION):
            raise CoreError("INVALID_ARGUMENT", "只可发送请求或通知")
        with transaction(self._db) as db:
            require_run(db, run)
            require_session(db, run.agent_id, sender_session)
            return self._accept(
                _Sender(run.agent_id, sender_session), agent_id, session_id, submission, kind
            )

    def _accept(
        self,
        sender: _Sender,
        agent_id: str,
        session_id: str,
        submission: Submission,
        kind: MessageKind,
    ) -> MessageReceipt:
        require_session(self._db, agent_id, session_id)
        previous = self._db.execute(
            TURN_VIEW
            + """
            WHERE m.sender_is_agent = ? AND m.sender_id = ? AND m.client_request_id = ?
        """,
            (sender.is_agent, sender.sender_id, submission.client_request_id),
        ).fetchone()
        if previous is not None:
            turn = turn_record(previous)
            original = (
                turn.delivery.agent_id,
                turn.delivery.session_id,
                turn.message.sender_session_id,
                turn.message.text,
                turn.message.kind,
            )
            if original != (agent_id, session_id, sender.session_id, submission.text, kind):
                raise InputError("IDEMPOTENCY_CONFLICT", "该请求编号已用于另一条消息")
            return MessageReceipt(turn, False)
        message_id, delivery_id, turn_id = uuid4().hex, uuid4().hex, uuid4().hex
        self._db.execute(
            """
            INSERT INTO messages (message_id, sender_id, sender_is_agent, sender_session_id,
                                  client_request_id, text, kind)
            VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
            (
                message_id,
                sender.sender_id,
                sender.is_agent,
                sender.session_id,
                submission.client_request_id,
                submission.text,
                kind,
            ),
        )
        self._db.execute(
            """
            INSERT INTO deliveries (delivery_id, message_id, agent_id, session_id, state)
            VALUES (?, ?, ?, ?, 'pending')
        """,
            (delivery_id, message_id, agent_id, session_id),
        )
        self._db.execute("INSERT INTO turns VALUES (?, ?)", (turn_id, delivery_id))
        return MessageReceipt(self.turn(agent_id, turn_id), True)

    def turn(self, agent_id: str, turn_id: str) -> TurnRecord:
        """读取指定接收 Agent 的轮次，离线时也可查询。"""
        row = self._db.execute(
            TURN_VIEW + " WHERE d.agent_id = ? AND t.turn_id = ?", (agent_id, turn_id)
        ).fetchone()
        if row is None:
            raise CoreError("TURN_NOT_FOUND", "Agent 的消息轮次不存在")
        return turn_record(row)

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
                UPDATE deliveries SET state = 'processing', instance_id = ? WHERE delivery_id = ?
            """,
                (run.instance_id, row["delivery_id"]),
            )
            return DeliveryClaim(run, self.turn(run.agent_id, row["turn_id"]))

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
            for message in (Message("user", row["text"]), Message("assistant", row["reply_text"]))
        )

    def complete(self, claim: DeliveryClaim, reply: str | None = None) -> TurnRecord:
        """原子提交请求回复和完成状态，通知只提交完成状态。"""
        with transaction(self._db) as db:
            turn = self.require_claim(claim)
            if turn.message.kind == MessageKind.REQUEST:
                _validate_reply(reply)
                db.execute(
                    """
                    INSERT INTO messages (message_id, sender_id, sender_is_agent, sender_session_id,
                                          text, kind, reply_to)
                    VALUES (?, ?, 1, ?, ?, 'response', ?)
                """,
                    (
                        uuid4().hex,
                        claim.run.agent_id,
                        turn.delivery.session_id,
                        reply,
                        turn.message.message_id,
                    ),
                )
            elif reply is not None:
                raise CoreError("INVALID_ARGUMENT", "通知无需回复")
            db.execute(
                "UPDATE deliveries SET state = 'completed' WHERE delivery_id = ?",
                (turn.delivery.delivery_id,),
            )
            return self.turn(claim.run.agent_id, turn.turn_id)

    def fail(self, claim: DeliveryClaim, error: str) -> TurnRecord:
        """以明确的错误结算当前领取，不生成回复。"""
        identifier(error, "轮次错误码")
        with transaction(self._db) as db:
            turn = self.require_claim(claim)
            db.execute(
                """
                UPDATE deliveries SET state = 'failed', error = ? WHERE delivery_id = ?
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
                UPDATE deliveries SET state = 'interrupted', error = 'TURN_ABORTED'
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
