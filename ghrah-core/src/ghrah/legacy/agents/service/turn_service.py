"""Core 的结构化模型与工具循环，不依赖具体模型后端。"""

import asyncio
import sqlite3
import traceback

from ghrah.legacy.ability.access import AbilityAccess
from ghrah.legacy.ability.records import ToolRef
from ghrah.legacy.agents.entity.directory import AgentRun
from ghrah.legacy.agents.entity.execution import TurnExecution
from ghrah.legacy.agents.entity.managed_effects import ManagedCallAddress
from ghrah.legacy.agents.entity.managed_input import HumanInputPort
from ghrah.legacy.agents.entity.model_usage import MeteredReply
from ghrah.legacy.agents.entity.turn_contracts import TurnToolPolicy
from ghrah.legacy.agents.entity.turn_state import ModelInput as ModelInput
from ghrah.legacy.agents.entity.turn_state import ToolCall as ToolCall
from ghrah.legacy.agents.entity.turn_state import ToolResult as ToolResult
from ghrah.legacy.agents.service.branch_compaction import BranchCompactions
from ghrah.legacy.agents.service.errors import TurnStoppedError
from ghrah.legacy.agents.service.iteration import initial_state
from ghrah.legacy.agents.service.model_decision import adopt_decision
from ghrah.legacy.agents.service.model_step import check_resume, next_reply, require_conversation
from ghrah.legacy.agents.service.model_usage import ModelUsage
from ghrah.legacy.agents.service.ports import ToolModel
from ghrah.legacy.agents.service.tool_service import TurnToolService
from ghrah.legacy.agents.service.turn_budget import TurnBudget
from ghrah.legacy.agents.service.turn_log import turn_log as _log
from ghrah.legacy.agents.service.turn_signal import HardPauseError as _HardPauseError
from ghrah.legacy.agents.service.turn_signal import TurnSignal as TurnSignal
from ghrah.legacy.chat.actor import ModelError
from ghrah.legacy.communication.records import DeliveryClaim, MessageKind, TurnRecord
from ghrah.legacy.communication.service import MessageService
from ghrah.legacy.errors import CoreError


class TurnExecutor:
    """在明确的投递领取范围内推进一个模型轮次。"""

    def __init__(
        self,
        db: sqlite3.Connection,
        messages: MessageService,
        abilities: AbilityAccess,
        usage: ModelUsage,
        compactions: BranchCompactions,
    ) -> None:
        self._db = db
        self._tools = TurnToolService(db, messages, abilities)
        self.completions = self._tools.completions
        self._messages = messages
        self._chains = messages.action_chains
        self._abilities = abilities
        self._usage = usage
        self._budget = TurnBudget(messages, compactions, usage)

    def active_branch(self, run: AgentRun) -> str | None:
        """返回当前工具调用的轮次分支。"""
        return self._tools.active_branch(run)

    def active_reply(self, run: AgentRun) -> tuple[str, str] | None:
        """读取当前工具调用的可见回复。"""
        return self._tools.active_reply(run)

    def active_managed_call(self, run: AgentRun) -> ManagedCallAddress | None:
        """核对领取并读取受管调用地址。"""
        return self._tools.active_managed_call(run)

    def active_tool_policy(self, run: AgentRun, entry: ToolRef) -> TurnToolPolicy | None:
        """核验系统入口并取得领取时的工具范围。"""
        return self._tools.active_tool_policy(run, entry)

    async def run_next(self, run: AgentRun, model: ToolModel) -> TurnRecord | None:
        """领取并推进一个待处理轮次，调用之间重新校验领取与授权。"""
        claim = self._messages.claim(run)
        if claim is None:
            _log.debug_idle(run.agent_id)
            return None
        return await self.execute(claim, model, TurnSignal())

    async def execute(
        self,
        claim: DeliveryClaim,
        model: ToolModel,
        signal: TurnSignal,
        *,
        human_input: HumanInputPort | None = None,
    ) -> TurnRecord:
        """推进已领取轮次，按其代次原子暂停或结算。"""
        turn_id = claim.turn.turn_id
        delivery = claim.turn.delivery
        _log.turn_started(
            turn_id,
            claim.run.agent_id,
            delivery.branch_id,
            delivery.delivery_id,
            resumed=claim.checkpoint is not None,
        )
        head = self._chains.head(claim.turn)
        try:
            state = initial_state(self._messages, claim)
        except CoreError as exc:
            if exc.code != "AGENT_STATE_UNAVAILABLE":
                raise
            failed = self._messages.fail(claim, exc.code, expected_head=head)
            _log.turn_failed(turn_id, exc.code)
            return failed
        _log.state(turn_id, state)
        execution = TurnExecution(claim, state, head, human_input)
        try:
            await self._generate(execution, model, signal)
            if self._messages.require_claim(claim).delivery.pause_mode:
                paused = self._messages.controls.suspend(claim, execution.head, execution.state)
                _log.turn_paused(turn_id, execution.state.iterations)
                return paused
            completed = self._messages.complete(
                claim,
                execution.state.reply if claim.turn.message.kind == MessageKind.REQUEST else None,
                expected_head=execution.head,
                allow_large_reply=bool(
                    execution.claim.tool_policy and execution.claim.tool_policy.supports_large_reply
                ),
            )
            _log.turn_completed(turn_id, execution.state.iterations)
            return completed
        except TurnStoppedError as stopped:
            _log.turn_settled(turn_id, stopped.turn.delivery.state)
            return stopped.turn
        except _HardPauseError:
            paused = self._messages.controls.suspend(claim, execution.head, execution.state)
            _log.turn_hard_paused(turn_id, execution.state.iterations)
            return paused
        except asyncio.CancelledError:
            _log.turn_cancelled(turn_id)
            try:
                self._messages.abort_claim(claim, expected_head=execution.head)
            except CoreError as exc:
                if exc.code not in ("STALE_AGENT_RUN", "STALE_DELIVERY"):
                    raise
            raise
        except (CoreError, ModelError) as exc:
            if exc.code in ("STALE_AGENT_RUN", "STALE_DELIVERY"):
                _log.turn_stale(turn_id, exc.code)
                raise
            current = self._messages.require_claim(claim)
            if current.delivery.pause_mode or (
                claim.checkpoint is not None
                and exc.code in ("MODEL_CONFIGURATION_UNAVAILABLE", "CONVERSATION_UNAVAILABLE")
            ):
                paused = self._messages.controls.suspend(
                    claim, execution.head, execution.state, reason=exc.code
                )
                _log.turn_exception_paused(turn_id, exc.code)
                return paused
            failed = self._messages.fail(
                claim,
                exc.code,
                expected_head=execution.head,
                diagnostic="".join(traceback.TracebackException.from_exception(exc).format()),
            )

            _log.turn_failed(turn_id, exc.code)
            return failed

    async def _generate(
        self, execution: TurnExecution, model: ToolModel, signal: TurnSignal
    ) -> None:
        claim, state = execution.claim, execution.state
        managed = getattr(model, "managed_tool_calls", False) is True
        policy = claim.tool_policy
        check_resume(self._db, self._abilities, execution, model, managed=managed)
        if state.reply is not None or self._messages.require_claim(claim).delivery.pause_mode:
            return
        previous_text = next(
            (
                item.visible_text
                for item in reversed(state.active_inputs)
                if isinstance(item, ToolCall) and item.visible_text.strip()
            ),
            "",
        )
        if managed:
            previous_text = await self._tools.resume_tool_batch(execution, signal, previous_text)
        elif state.iterations and policy:
            batch = self._tools.ledger.batch(claim, state.iterations)
            if batch and not any(
                isinstance(x, ToolCall) and x.call_id == batch[0].call.call_id
                for x in state.active_inputs
            ):
                previous_text = await self._tools.legacy_result(
                    execution, signal, batch[0].call, policy.legacy, previous_text
                )
        seen = {item.call_id for item in state.active_inputs if isinstance(item, ToolCall)}
        while state.reply is None and not self._messages.require_claim(claim).delivery.pause_mode:
            reply = await next_reply(
                self._db,
                self._messages,
                self._abilities,
                self._budget,
                execution,
                model,
                signal,
                managed=managed,
            )
            if reply is None or self._messages.require_claim(execution.claim).delivery.pause_mode:
                return
            request, answer = reply
            claim, state = execution.claim, execution.state
            call_id, tools = request.call_id, request.tools
            receipt = answer if isinstance(answer, MeteredReply) else None
            execution.head = adopt_decision(
                self._usage,
                self._chains,
                self._tools.ledger,
                claim,
                execution.head,
                state,
                answer,
                call_id,
                tools,
                seen,
                managed=managed,
            )
            state.iterations += 1
            if receipt:
                if receipt.error is not None:
                    error = ModelError(receipt.error)
                    if receipt.diagnostic:
                        error.add_note(receipt.diagnostic)
                    raise error
                if receipt.tool_calls:
                    _log.tool_batch_planned(
                        claim.turn.turn_id,
                        call_id,
                        iteration=state.iterations,
                        count=len(receipt.tool_calls),
                    )
                    previous_text = await self._tools.resume_tool_batch(
                        execution, signal, previous_text
                    )
                    continue
                answer = receipt.text
            if isinstance(answer, str):
                require_conversation(self._abilities, claim, request.model)
                state.reply = answer
                return
            previous_text = await self._tools.legacy_result(
                execution, signal, answer, tools, previous_text
            )
