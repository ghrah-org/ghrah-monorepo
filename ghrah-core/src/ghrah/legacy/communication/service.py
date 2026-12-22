"""消息受理、定向队列与一次运行实例的轮次结算。"""

import sqlite3
from collections.abc import Callable, Sequence
from uuid import uuid4

from ghrah.legacy.ability.access import AbilityAccess
from ghrah.legacy.agents.entity.branch_compaction_queue import BranchCompactionLease
from ghrah.legacy.agents.entity.directory import AgentRun
from ghrah.legacy.agents.entity.execution_policy import SlotLimits
from ghrah.legacy.agents.entity.managed_effects import ManagedCallAddress
from ghrah.legacy.agents.entity.turn_contracts import BranchAdmission, ModelCandidate, TurnAdmission
from ghrah.legacy.agents.entity.turn_state import ModelInput
from ghrah.legacy.agents.service.action_chain import ActionChains
from ghrah.legacy.agents.service.directory import require_agent, require_run
from ghrah.legacy.agents.service.turn_tool_policies import TurnToolPolicies
from ghrah.legacy.chat.actor import MAX_REPLY_BYTES, Message
from ghrah.legacy.communication.acceptance import MessageAcceptance, Sender, require_branch
from ghrah.legacy.communication.background_results import BackgroundResults
from ghrah.legacy.communication.consumption import candidates, consume
from ghrah.legacy.communication.dispatch import claim_next, model_candidate, scheduling_status
from ghrah.legacy.communication.human_input import HumanInputs
from ghrah.legacy.communication.managed_messages import send_managed
from ghrah.legacy.communication.queries import (
    TURN_VIEW,
    RoomToolStatus,
    delivery_view,
    read_delivery,
    read_external_message,
    read_turn,
    recent_turns,
    room_tool_statuses,
    turn_context,
    turn_record,
    validate_page,
)
from ghrah.legacy.communication.records import (
    BranchTarget,
    DeliveryClaim,
    DeliveryRecord,
    DeliveryView,
    MessageBatchReceipt,
    MessageKind,
    MessageReceipt,
    RoomAddress,
    TurnRecord,
)
from ghrah.legacy.communication.room_history import archive_history, history_bounds, link_message
from ghrah.legacy.communication.submission import InputError, Submission
from ghrah.legacy.communication.turn_control import (
    TurnControl,
    interrupt,
    require_claim,
    require_head,
)
from ghrah.legacy.errors import CoreError
from ghrah.legacy.persistence.database import transaction
from ghrah.legacy.validation import encoded_size, identifier


class MessageService:
    """由 Core 独占写入消息、接收进度与回复。"""

    def __init__(self, db: sqlite3.Connection, abilities: AbilityAccess) -> None:
        self._db, self.action_chains = db, ActionChains(db)
        self._acceptance = MessageAcceptance(db)
        self.tool_policies = TurnToolPolicies(db, abilities)
        self.controls = TurnControl(db)
        self.human_inputs = HumanInputs(db)
        self.background_results = BackgroundResults(db, self._acceptance)

    def default_target(self, agent_id: str) -> BranchTarget:
        """取得独立默认分支的稳定投递地址。"""
        with transaction(self._db) as db:
            require_agent(db, agent_id)
            return BranchTarget(agent_id, self.action_chains.reserve_main(agent_id))

    def accept_external(
        self, sender_id: str, target: BranchTarget, submission: Submission
    ) -> MessageReceipt:
        """向明确分支受理来自宿主已验证身份的外部请求。"""
        receipt = self.accept_external_many(sender_id, (target,), submission)
        (item,) = receipt.deliveries
        return MessageReceipt(item, receipt.created)

    def accept_external_many(
        self,
        sender_id: str,
        targets: Sequence[BranchTarget],
        submission: Submission,
        *,
        kind: MessageKind = MessageKind.REQUEST,
        room: RoomAddress | None = None,
        allow_new: bool = True,
    ) -> MessageBatchReceipt:
        """只向明确的 Agent 分支投递。已有 Room 读端所需的关联随投递一起提交。"""
        identifier(sender_id, "外部发送者标识")
        if room is None and any(block.type != "text" for block in submission.blocks):
            raise InputError("INVALID_ARGUMENT", "附件引用需要已验证的来源")
        with transaction(self._db):
            receipt = self._acceptance.accept(
                Sender(sender_id), tuple(targets), submission, kind, allow_new=allow_new, room=room
            )
            return link_message(self._db, receipt, room)

    def external_message(
        self,
        sender_id: str,
        message_id: str | None = None,
        *,
        delivery_id: str | None = None,
        turn_id: str | None = None,
    ) -> tuple[DeliveryView, ...]:
        """按消息、投递或触发轮次回读原外部发送者的回执。"""
        return read_external_message(
            self._db, sender_id, message_id=message_id, delivery_id=delivery_id, turn_id=turn_id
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
        if any(block.type != "text" for block in submission.blocks):
            raise InputError("INVALID_ARGUMENT", "附件引用需要已验证的来源")
        with transaction(self._db):
            turn = self.require_claim(claim)
            delivery = turn.delivery
            source = Sender(delivery.agent_id, delivery.branch_id, turn.turn_id)
            return self._acceptance.accept(
                source, tuple(targets), submission, kind, allow_new=allow_new
            )

    def send_managed(
        self, abilities: AbilityAccess, principal: str, address: ManagedCallAddress, arguments: dict
    ) -> tuple[dict[str, str], bool]:
        """在同一 Core 事务提交持久消息并留下逻辑调用回执。"""
        return send_managed(self._db, self._acceptance, abilities, principal, address, arguments)

    def sent_message(self, run: AgentRun, message_id: str) -> tuple[DeliveryView, ...]:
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
        return tuple(delivery_view(row) for row in rows)

    def room_turns(
        self, room: RoomAddress, *, before: int | None = None, after: int = 0, limit: int = 20
    ) -> tuple[DeliveryView, ...]:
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

    def delivery(self, agent_id: str, delivery_id: str) -> DeliveryView:
        """读取尚在排队或已被轮次采用的投递。"""
        return read_delivery(self._db, agent_id, delivery_id)

    def turn(self, agent_id: str, turn_id: str) -> TurnRecord:
        """读取指定接收 Agent 的轮次，离线时也可查询。"""
        return read_turn(self._db, agent_id, turn_id)

    def branch_turns(
        self, target: BranchTarget, room: RoomAddress | None, *, before: int | None, limit: int
    ) -> tuple[DeliveryView, ...]:
        """按分支与渠道读取轮次以及可见的派生历史。"""
        require_branch(self._db, target)
        return recent_turns(
            self._db,
            room,
            before,
            limit,
            target=target,
        )

    def branch_mailbox(
        self, target: BranchTarget, *, after: int = 0, limit: int = 30
    ) -> tuple[DeliveryView, ...]:
        """按持久受理顺序读取指定分支的投递及回执。"""
        require_branch(self._db, target)
        validate_page(after, limit)
        rows = self._db.execute(
            TURN_VIEW
            + """WHERE d.agent_id = ? AND d.branch_id = ? AND d.sequence > ?
                           ORDER BY d.sequence LIMIT ?""",
            (target.agent_id, target.branch_id, after, limit),
        )
        return tuple(delivery_view(row) for row in rows)

    def sent(
        self, source: BranchTarget, *, after: int = 0, limit: int = 30
    ) -> tuple[DeliveryView, ...]:
        """读取指定分支发出的请求、通知和关联回复。"""
        require_branch(self._db, source)
        validate_page(after, limit)
        rows = self._db.execute(
            TURN_VIEW
            + """
            WHERE m.sender_is_agent = 1 AND m.sender_id = ? AND m.sender_branch_id = ?
                AND d.sequence > ?
            ORDER BY d.sequence LIMIT ?
        """,
            (source.agent_id, source.branch_id, after, limit),
        )
        return tuple(delivery_view(row) for row in rows)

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
        turns = self.active_turns(run)
        return turns[0].turn_id if len(turns) == 1 else None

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

    def require_model_attempt(self, claim: DeliveryClaim, call_id: str) -> None:
        """映射大输入时只允许读取本代次已派发且尚未回报的请求。"""
        turn = self.require_claim(claim)
        if not self._db.execute(
            """SELECT 1 FROM model_attempts a JOIN model_iterations i USING(request_id)
               JOIN turn_tool_snapshots s USING(turn_id,iteration)
               WHERE a.call_id=? AND i.turn_id=? AND a.generation=? AND a.instance_id=?
                   AND s.configuration_node_id=? AND a.status='dispatched'""",
            (
                call_id,
                turn.turn_id,
                turn.delivery.execution_generation,
                claim.run.instance_id,
                claim.configuration.source_node_id,
            ),
        ).fetchone():
            raise CoreError("STALE_DELIVERY", "模型输入不属于当前请求")

    def supplements(self, claim: DeliveryClaim) -> tuple[DeliveryView, ...]:
        """读取当前领取允许采用的补充，预算预检期间不改变投递状态。"""
        return candidates(self._db, self.require_claim(claim))

    def consume_supplements(
        self,
        claim: DeliveryClaim,
        delivery_ids: tuple[str, ...],
        *,
        iteration: int,
        expected_head: str,
    ) -> str:
        """在当前领取下记录补充及其采用顺序，返回新的分支头。"""
        return consume(self._db, self.action_chains, claim, delivery_ids, iteration, expected_head)

    def context(self, claim: DeliveryClaim) -> tuple[Message, ...]:
        """读取本轮基点可见的近期对话。"""
        items, _ = turn_context(self._db, self.require_claim(claim), structured=False)
        return tuple(item for item in items if isinstance(item, Message))

    def history_inputs(self, claim: DeliveryClaim) -> tuple[tuple[ModelInput, ...], int]:
        """同时读取历史与原文起点，避免把独立摘要算作某一轮的用户补充。"""
        return turn_context(self._db, self.require_claim(claim))

    def complete(
        self,
        claim: DeliveryClaim,
        reply: str | None = None,
        *,
        expected_head: str | None = None,
        before_settle: Callable[[], None] | None = None,
        allow_large_reply: bool = False,
    ) -> TurnRecord:
        """原子提交请求回复和完成状态，通知只提交完成状态。"""
        with transaction(self._db) as db:
            turn = self.require_claim(claim)
            require_head(db, turn.delivery.branch_id, expected_head)
            reply_id = None
            if turn.message.kind == MessageKind.REQUEST:
                _validate_reply(reply, allow_large=allow_large_reply)
                reply_id = uuid4().hex
                db.execute(
                    """
                    INSERT INTO messages (message_id, sender_id, sender_is_agent,
                                          sender_branch_id, sender_turn_id, text, kind, reply_to)
                    VALUES (?, ?, 1, ?, ?, ?, 'response', ?)
                """,
                    (
                        reply_id,
                        claim.run.agent_id,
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
            if reply_id is not None:
                self.action_chains.adopt_reply(turn, reply_id)
            db.execute(
                "UPDATE deliveries SET state = 'completed', reply_message_id = ?, "
                "finished_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now') "
                "WHERE delivery_id = ?",
                (reply_id, turn.delivery.delivery_id),
            )
            return self.turn(claim.run.agent_id, turn.turn_id)

    def fail(
        self,
        claim: DeliveryClaim,
        error: str,
        *,
        expected_head: str | None = None,
        diagnostic: str | None = None,
    ) -> TurnRecord:
        """以明确的错误结算当前领取，不生成回复。"""
        identifier(error, "轮次错误码")
        with transaction(self._db) as db:
            turn = self.require_claim(claim)
            require_head(db, turn.delivery.branch_id, expected_head)
            if diagnostic:
                db.execute(
                    "INSERT INTO turn_failure_logs VALUES (?, ?, ?, ?)",
                    (
                        turn.turn_id,
                        turn.delivery.execution_generation,
                        claim.run.instance_id,
                        diagnostic,
                    ),
                )
            db.execute(
                """
                UPDATE deliveries SET state = 'failed', error = ?,
                    finished_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now') WHERE delivery_id = ?
            """,
                (error, turn.delivery.delivery_id),
            )
            return self.turn(claim.run.agent_id, turn.turn_id)

    def abort_claim(self, claim: DeliveryClaim, *, expected_head: str | None = None) -> TurnRecord:
        """只结算调用者仍持有的领取，防止旧取消回调影响新代次。"""
        with transaction(self._db):
            turn = self.require_claim(claim)
            require_head(self._db, turn.delivery.branch_id, expected_head)
            return interrupt(self._db, turn)

    def abort(self, agent_id: str, turn_id: str) -> TurnRecord:
        """按轮次放弃排队或领取的投递，保留已结算的事实。"""
        with transaction(self._db):
            return interrupt(self._db, self.turn(agent_id, turn_id))


def _validate_reply(reply: str | None, *, allow_large: bool) -> None:
    if not isinstance(reply, str) or not reply.strip():
        raise CoreError("EMPTY_REPLY", "请求须有回复文本")
    try:
        size = encoded_size(reply)
    except UnicodeError as exc:
        raise CoreError("INVALID_REPLY", "回复编码无效") from exc
    if not allow_large and size > MAX_REPLY_BYTES:
        raise CoreError("REPLY_TOO_LARGE", "回复超过允许大小")
