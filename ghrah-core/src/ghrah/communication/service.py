"""消息受理、定向队列与一次运行实例的轮次结算。"""

import sqlite3
from collections.abc import Callable, Sequence
from uuid import uuid4

from ghrah.ability.access import AbilityAccess
from ghrah.agents.action_chain import ActionChains
from ghrah.agents.branch_compaction_queue import BranchCompactionLease
from ghrah.agents.directory import AgentRun, require_run, require_session
from ghrah.agents.execution_policy import SlotLimits
from ghrah.agents.managed_effects import ManagedCallAddress
from ghrah.agents.turn_contracts import BranchAdmission, ModelCandidate, TurnAdmission
from ghrah.agents.turn_tool_policies import TurnToolPolicies
from ghrah.chat.actor import MAX_REPLY_BYTES, Message
from ghrah.communication.acceptance import (
    MessageAcceptance,
    MessageTarget,
    Sender,
    branch_session,
)
from ghrah.communication.dispatch import claim_next, model_candidate, scheduling_status
from ghrah.communication.human_input import HumanInputs
from ghrah.communication.managed_messages import send_managed
from ghrah.communication.queries import (
    TURN_VIEW,
    RoomToolStatus,
    read_turn,
    recent_turns,
    room_tool_statuses,
    turn_context,
    turn_record,
    validate_page,
)
from ghrah.communication.records import (
    BranchTarget,
    DeliveryClaim,
    DeliveryRecord,
    DeliveryTarget,
    MessageBatchReceipt,
    MessageKind,
    MessageReceipt,
    RoomAddress,
    TurnRecord,
)
from ghrah.communication.room_history import archive_history, history_bounds
from ghrah.communication.submission import Submission
from ghrah.communication.turn_control import TurnControl, interrupt, require_claim, require_head
from ghrah.errors import CoreError
from ghrah.persistence.database import transaction
from ghrah.validation import encoded_size, identifier


class MessageService:
    """由 Core 独占写入消息、接收进度与回复。"""

    def __init__(self, db: sqlite3.Connection, abilities: AbilityAccess) -> None:
        self._db, self.action_chains = db, ActionChains(db)
        self._acceptance = MessageAcceptance(db)
        self.tool_policies = TurnToolPolicies(db, abilities)
        self.controls = TurnControl(db)
        self.human_inputs = HumanInputs(db)

    def default_target(self, agent_id: str, session_id: str) -> BranchTarget:
        """为旧 Session 取得稳定的默认投递地址。"""
        with transaction(self._db) as db:
            require_session(db, agent_id, session_id)
            return BranchTarget(agent_id, self.action_chains.reserve_main(session_id))

    def branch_target(self, agent_id: str, session_id: str, branch_id: str) -> BranchTarget:
        """核对显式分支属于受信宿主选定的会话。"""
        target = BranchTarget(agent_id, branch_id)
        if branch_session(self._db, target) != session_id:
            raise CoreError("BRANCH_NOT_FOUND", "分支不属于指定会话")
        return target

    def branch_session_id(self, target: BranchTarget) -> str:
        """查询目标分支所属的兼容会话。"""
        return branch_session(self._db, target)

    def accept_external(
        self, sender_id: str, target: BranchTarget, submission: Submission
    ) -> MessageReceipt:
        """向明确分支受理来自宿主已验证身份的外部请求。"""
        receipt = self.accept_external_many(sender_id, (target,), submission)
        return MessageReceipt(receipt.turns[0], receipt.created)

    def accept_external_many(
        self,
        sender_id: str,
        targets: Sequence[MessageTarget],
        submission: Submission,
        *,
        room: RoomAddress | None = None,
        allow_new: bool = True,
    ) -> MessageBatchReceipt:
        """原子受理一个外部请求及宿主核定的全部接收目标。"""
        identifier(sender_id, "外部发送者标识")
        with transaction(self._db):
            return self._acceptance.accept(
                Sender(sender_id),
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
        """回放旧会话发信的持久回执。"""
        receipt = self.send_many(
            run, sender_session, (DeliveryTarget(agent_id, session_id),), submission, kind=kind
        )
        return MessageReceipt(receipt.turns[0], receipt.created)

    def send_many(
        self,
        run: AgentRun,
        sender_session: str,
        targets: Sequence[MessageTarget],
        submission: Submission,
        *,
        kind: MessageKind = MessageKind.REQUEST,
    ) -> MessageBatchReceipt:
        """回放 Session 发信回执。新发信由 send_from 绑定准确领取。"""
        with transaction(self._db) as db:
            require_run(db, run)
            require_session(db, run.agent_id, sender_session)
            source = Sender(
                run.agent_id, sender_session, self.action_chains.reserve_main(sender_session)
            )
            return self._acceptance.accept(
                source, tuple(targets), submission, kind, allow_new=False
            )

    def send_from(
        self,
        claim: DeliveryClaim,
        targets: Sequence[BranchTarget],
        submission: Submission,
        *,
        kind: MessageKind = MessageKind.REQUEST,
        allow_new: bool = True,
    ) -> MessageBatchReceipt:
        """从已领取轮次确定发信的分支与轮次，并向确切分支投递。"""
        with transaction(self._db):
            turn = self.require_claim(claim)
            delivery = turn.delivery
            source = Sender(
                delivery.agent_id, delivery.session_id, delivery.branch_id, turn.turn_id
            )
            return self._acceptance.accept(
                source, tuple(targets), submission, kind, allow_new=allow_new
            )

    def send_managed(
        self, abilities: AbilityAccess, project: str, address: ManagedCallAddress, arguments: dict
    ) -> tuple[dict[str, str], bool]:
        """在同一 Core 事务提交持久消息并留下逻辑调用回执。"""
        return send_managed(self._db, self._acceptance, abilities, project, address, arguments)

    def sent_message(self, run: AgentRun, message_id: str) -> tuple[TurnRecord, ...]:
        """活动发送者按消息标识读回自己的投递和回复。"""
        require_run(self._db, run)
        identifier(message_id, "消息标识")
        rows = self._db.execute(
            TURN_VIEW
            + """WHERE m.sender_is_agent = 1 AND m.sender_id = ?
                           AND m.message_id = ? ORDER BY d.sequence""",
            (run.agent_id, message_id),
        ).fetchall()
        if not rows:
            raise CoreError("MESSAGE_NOT_FOUND", "没有该 Agent 发出的消息")
        return tuple(turn_record(row) for row in rows)

    def room_turns(
        self, room: RoomAddress, *, before: int | None = None, after: int = 0, limit: int = 20
    ) -> tuple[TurnRecord, ...]:
        """从最新向前读取 Room 的真实投递，游标排除已见记录。"""
        return recent_turns(self._db, room, before, limit, after=after)

    def room_archive_through(self, room: RoomAddress) -> int:
        """读取自动和手动归档共同确定的位置。"""
        return history_bounds(self._db, room)[0]

    def archive_room_history(self, room: RoomAddress) -> bool:
        """在 Core 写入 Room 的手动归档位置。"""
        return archive_history(self._db, room)

    def room_tool_statuses(
        self, room: RoomAddress, turn_ids: tuple[str, ...]
    ) -> dict[str, list[RoomToolStatus]]:
        """读取当前 Room 中这些轮次的受管工具状态。"""
        return room_tool_statuses(self._db, room, turn_ids)

    def turn(self, agent_id: str, turn_id: str) -> TurnRecord:
        """读取指定接收 Agent 的轮次，离线时也可查询。"""
        return read_turn(self._db, agent_id, turn_id)

    def session_turns(
        self,
        target: DeliveryTarget,
        room: RoomAddress | None,
        *,
        before: int | None,
        limit: int,
        branch_id: str | None = None,
    ) -> tuple[TurnRecord, ...]:
        """按持久顺序读取会话或指定分支的一页，限定在原投递范围内。"""
        require_session(self._db, target.agent_id, target.session_id)
        if branch_id is not None:
            self.branch_target(target.agent_id, target.session_id, branch_id)
        return recent_turns(self._db, room, before, limit, target=target, branch_id=branch_id)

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

    def branch_mailbox(
        self, target: BranchTarget, *, after: int = 0, limit: int = 30
    ) -> tuple[TurnRecord, ...]:
        """按持久受理顺序读取指定分支的投递及回执。"""
        branch_session(self._db, target)
        validate_page(after, limit)
        rows = self._db.execute(
            TURN_VIEW
            + """WHERE d.agent_id = ? AND d.branch_id = ? AND d.sequence > ?
                           ORDER BY d.sequence LIMIT ?""",
            (target.agent_id, target.branch_id, after, limit),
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

    def claim(
        self,
        run: AgentRun,
        *,
        slots: int | SlotLimits = 1,
        allow_shared: bool = False,
        local_branches: tuple[str, ...] = (),
        admission: TurnAdmission | BranchAdmission | None = None,
        local_deliveries: tuple[DeliveryRecord, ...] = (),
    ) -> DeliveryClaim | None:
        """按槽位上限领取分支队首，兼容入口默认独占。"""
        admission = admission or (TurnAdmission.SHARED if allow_shared else TurnAdmission.EXCLUSIVE)
        if slots == 1 and not isinstance(admission, BranchAdmission):
            admission = TurnAdmission.EXCLUSIVE
        claim = claim_next(
            self._db,
            self.action_chains,
            self.tool_policies,
            run,
            slots,
            admission,
            local_branches,
            local_deliveries,
        )
        assert claim is None or isinstance(claim, DeliveryClaim)
        return claim

    def claim_work(
        self,
        run: AgentRun,
        slots: SlotLimits,
        admission: TurnAdmission | BranchAdmission,
        local_deliveries: tuple[DeliveryRecord, ...],
        local_compactions: tuple[BranchCompactionLease, ...],
    ) -> DeliveryClaim | BranchCompactionLease | None:
        """为受管运行从同一调度事务领取对话轮次或分支压缩。"""
        return claim_next(
            self._db,
            self.action_chains,
            self.tool_policies,
            run,
            slots,
            admission,
            (),
            local_deliveries,
            branch_jobs=True,
            local_compactions=local_compactions,
        )

    def scheduling_status(
        self,
        run: AgentRun,
        slots: SlotLimits,
        admission: TurnAdmission | BranchAdmission,
        local_deliveries: tuple[DeliveryRecord, ...],
        local_compactions: tuple[BranchCompactionLease, ...] = (),
    ) -> tuple[int, str | None]:
        """读取实例队列的占用及等待原因。"""
        return scheduling_status(
            self._db,
            self.action_chains,
            self.tool_policies,
            run,
            slots,
            admission,
            local_deliveries,
            local_compactions,
        )

    def model_candidate(
        self,
        run: AgentRun,
        slots: SlotLimits,
        local_deliveries: tuple[DeliveryRecord, ...],
        local_compactions: tuple[BranchCompactionLease, ...],
    ) -> ModelCandidate | None:
        """取得下一个可能声明工具的候选端点，随后仍须在领取事务内复核。"""
        return model_candidate(
            self._db,
            self.action_chains,
            self.tool_policies,
            run,
            slots,
            local_deliveries,
            local_compactions,
        )

    def processing_claim(self, run: AgentRun) -> DeliveryClaim | None:
        """返回本次实例仍在处理的投递。"""
        turn_id = self.processing_turn_id(run)
        if turn_id is None:
            return None
        turn = self.turn(run.agent_id, turn_id)
        configuration = self.action_chains.claimed_configuration(turn)
        policy = self.tool_policies.read(turn_id, configuration)
        return DeliveryClaim(
            run,
            turn,
            configuration,
            endpoint_revision=policy.endpoint_revision if policy else None,
            tool_policy=policy,
        )

    def processing_turn_id(self, run: AgentRun) -> str | None:
        """读取当前实例正在处理的轮次标识。"""
        scope = self.processing_turn_scope(run)
        return scope[0] if scope else None

    def processing_turn_scope(self, run: AgentRun) -> tuple[str, str] | None:
        """兼容读面只在来源唯一时投影单个轮次。"""
        turns = self.active_turns(run)
        if len(turns) != 1:
            return None
        return turns[0].turn_id, turns[0].delivery.session_id

    def active_turns(self, run: AgentRun) -> tuple[TurnRecord, ...]:
        """读取当前实例所有有效领取，以持久投递顺序返回。"""
        require_run(self._db, run)
        return self._control_turns(
            run.agent_id, "d.instance_id = ? AND d.state = 'processing'", (run.instance_id,)
        )

    def suspended_turns(self, agent_id: str) -> tuple[TurnRecord, ...]:
        """读取仍占分支队首的挂起和等待继续轮次。"""
        return self._control_turns(agent_id, "d.state IN ('paused', 'resume_queued')", (), limit=50)

    def branch_control_turn(self, target: BranchTarget) -> TurnRecord | None:
        """读取该分支正在执行或挂起的队首，空闲分支没有控制目标。"""
        rows = self._control_turns(
            target.agent_id,
            "d.branch_id = ? AND d.state IN ('processing', 'paused', 'resume_queued')",
            (target.branch_id,),
            limit=1,
        )
        return rows[0] if rows else None

    def _control_turns(
        self, agent_id: str, condition: str, params: tuple, *, limit: int = -1
    ) -> tuple[TurnRecord, ...]:
        rows = self._db.execute(
            TURN_VIEW + f" WHERE d.agent_id = ? AND {condition} ORDER BY d.sequence LIMIT ?",
            (agent_id, *params, limit),
        )
        return tuple(turn_record(row) for row in rows)

    def require_claim(self, claim: DeliveryClaim) -> TurnRecord:
        """检查轮次仍由这次运行领取，供工具执行和结算共同使用。"""
        return require_claim(self._db, claim)

    def context(self, claim: DeliveryClaim) -> tuple[Message, ...]:
        """读取本轮基点可见的近期对话。"""
        return turn_context(self._db, self.require_claim(claim))

    def complete(
        self,
        claim: DeliveryClaim,
        reply: str | None = None,
        *,
        expected_head: str | None = None,
        before_settle: Callable[[], None] | None = None,
    ) -> TurnRecord:
        """原子提交请求回复和完成状态，通知只提交完成状态。"""
        with transaction(self._db) as db:
            turn = self.require_claim(claim)
            require_head(db, turn.delivery.branch_id, expected_head)
            reply_id = None
            if turn.message.kind == MessageKind.REQUEST:
                _validate_reply(reply)
                reply_id = uuid4().hex
                db.execute(
                    """
                    INSERT INTO messages (message_id, sender_id, sender_is_agent, sender_session_id,
                                          sender_branch_id, sender_turn_id, text, kind, reply_to)
                    VALUES (?, ?, 1, ?, ?, ?, ?, 'response', ?)
                """,
                    (
                        reply_id,
                        claim.run.agent_id,
                        turn.delivery.session_id,
                        turn.delivery.branch_id,
                        turn.turn_id,
                        reply,
                        turn.message.message_id,
                    ),
                )
            elif reply is not None:
                raise CoreError("INVALID_ARGUMENT", "通知无需回复")
            if before_settle is not None:
                before_settle()
            db.execute(
                "UPDATE deliveries SET state = 'completed', reply_message_id = ?, "
                "finished_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now') "
                "WHERE delivery_id = ?",
                (reply_id, turn.delivery.delivery_id),
            )
            return self.turn(claim.run.agent_id, turn.turn_id)

    def fail(
        self, claim: DeliveryClaim, error: str, *, expected_head: str | None = None
    ) -> TurnRecord:
        """以明确的错误结算当前领取，不生成回复。"""
        identifier(error, "轮次错误码")
        with transaction(self._db) as db:
            turn = self.require_claim(claim)
            require_head(db, turn.delivery.branch_id, expected_head)
            db.execute(
                """
                UPDATE deliveries SET state = 'failed', error = ?,
                    finished_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now') WHERE delivery_id = ?
            """,
                (error, turn.delivery.delivery_id),
            )
            return self.turn(claim.run.agent_id, turn.turn_id)

    def abort_claim(self, claim: DeliveryClaim) -> TurnRecord:
        """只结算调用者仍持有的领取，防止旧取消回调影响新代次。"""
        with transaction(self._db):
            return interrupt(self._db, self.require_claim(claim))

    def abort(self, agent_id: str, turn_id: str) -> TurnRecord:
        """按轮次放弃排队或领取的投递，保留已结算的事实。"""
        with transaction(self._db):
            return interrupt(self._db, self.turn(agent_id, turn_id))


def _validate_reply(reply: str | None) -> None:
    if not isinstance(reply, str) or not reply.strip():
        raise CoreError("EMPTY_REPLY", "请求须有回复文本")
    try:
        size = encoded_size(reply)
    except UnicodeError as exc:
        raise CoreError("INVALID_REPLY", "回复编码无效") from exc
    if size > MAX_REPLY_BYTES:
        raise CoreError("REPLY_TOO_LARGE", "回复超过允许大小")
