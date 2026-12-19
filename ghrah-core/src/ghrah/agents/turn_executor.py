"""Core 的结构化模型与工具循环，不依赖具体模型后端。"""

import asyncio
import sqlite3
import traceback
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Protocol

from ghrah.ability.access import AbilityAccess
from ghrah.ability.records import BoundTool, JsonValue, ToolOutcome, ToolRef
from ghrah.ability.system_entries import CONFIGURATION_ACTIONS, END_TASK
from ghrah.agents.action_chain import StepKind
from ghrah.agents.branch_compaction import BranchCompactions
from ghrah.agents.directory import AgentRun
from ghrah.agents.iteration import initial_state
from ghrah.agents.managed_effects import ManagedCallAddress
from ghrah.agents.managed_input import HumanInputPort, InputRequest, needs_input, prepare_input
from ghrah.agents.managed_tools import (
    LogicalToolCall,
    ManagedToolLedger,
)
from ghrah.agents.model_decision import adopt_decision
from ghrah.agents.model_step import check_resume, next_reply, require_conversation
from ghrah.agents.model_usage import MeteredReply, ModelUsage
from ghrah.agents.termination import TurnCompletion, completion_text
from ghrah.agents.tool_approval import ApprovedPlan, DirectPlan, ExecutionPlan
from ghrah.agents.tool_invocation import ManagedInvocation, resolve_invocation
from ghrah.agents.tool_projection import model_pair
from ghrah.agents.turn_actions import update_default_tools
from ghrah.agents.turn_budget import TurnBudget
from ghrah.agents.turn_completion import CompletionCall, TurnCompletions
from ghrah.agents.turn_contracts import TurnToolPolicy
from ghrah.agents.turn_signal import HardPauseError as _HardPauseError
from ghrah.agents.turn_signal import TurnSignal as TurnSignal
from ghrah.agents.turn_state import ExecutionCheckpoint
from ghrah.agents.turn_state import ModelInput as ModelInput
from ghrah.agents.turn_state import ToolCall as ToolCall
from ghrah.agents.turn_state import ToolResult as ToolResult
from ghrah.chat.actor import ModelError
from ghrah.communication.managed_messages import effect_receipt
from ghrah.communication.records import DeliveryClaim, MessageKind, TurnRecord
from ghrah.communication.service import MessageService
from ghrah.errors import CoreError
from ghrah.persistence.database import transaction


class _TurnStoppedError(Exception):
    def __init__(self, turn: TurnRecord) -> None:
        self.turn = turn


@dataclass(frozen=True, slots=True)
class _ActiveCall:
    claim: DeliveryClaim
    visible_text: str
    previous_text: str
    address: ManagedCallAddress | None = None


@dataclass(slots=True)
class _Execution:
    claim: DeliveryClaim
    state: ExecutionCheckpoint
    head: str
    human_input: HumanInputPort | None


class ToolModel(Protocol):
    """宿主注入的结构化模型端口。"""

    supports_conversation: bool

    async def step(
        self, inputs: tuple[ModelInput, ...], tools: tuple[BoundTool, ...]
    ) -> str | ToolCall | MeteredReply:
        """返回本轮回复或请求执行一个可见工具。"""
        ...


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
        self._ledger = ManagedToolLedger(db)
        self.completions = TurnCompletions(abilities, messages)
        self._messages = messages
        self._chains = messages.action_chains
        self._abilities = abilities
        self._usage = usage
        self._budget = TurnBudget(messages, compactions, usage)
        self._current: ContextVar[_ActiveCall | None] = ContextVar("ability_call", default=None)

    def active_branch(self, run: AgentRun) -> str | None:
        """返回当前调用任务的轮次分支。"""
        current = self._current.get()
        if current is None or current.claim.run != run:
            return None
        return self._messages.require_claim(current.claim).delivery.branch_id

    def active_reply(self, run: AgentRun) -> tuple[str, str] | None:
        """读取当前工具调用的可见文本及本轮前一次可见回复。"""
        current = self._current.get()
        if current is None or current.claim.run != run:
            return None
        self._messages.require_claim(current.claim)
        return current.visible_text, current.previous_text

    def active_managed_call(self, run: AgentRun) -> ManagedCallAddress | None:
        """读取当前受管工具的可信地址并重新核对领取。"""
        current = self._current.get()
        if current is None or current.claim.run != run:
            return None
        self._messages.require_claim(current.claim)
        return current.address

    def active_tool_policy(self, run: AgentRun, entry: ToolRef) -> TurnToolPolicy | None:
        """只向持有该系统入口的有效受管调用提供领取范围。"""
        address = self.active_managed_call(run)
        current = self._current.get()
        policy = current.claim.tool_policy if current is not None else None
        if (
            address
            and policy
            and any(
                tool.ref == entry and tool.binding_id == address.binding_id
                for tool in policy.managed
            )
        ):
            return policy
        return None

    async def run_next(self, run: AgentRun, model: ToolModel) -> TurnRecord | None:
        """领取并推进一个待处理轮次，调用之间重新校验领取与授权。"""
        claim = self._messages.claim(run)
        if claim is None:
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
        head = self._chains.head(claim.turn)
        try:
            state = initial_state(self._messages, claim)
        except CoreError as exc:
            if exc.code != "AGENT_STATE_UNAVAILABLE":
                raise
            return self._messages.fail(claim, exc.code, expected_head=head)
        execution = _Execution(claim, state, head, human_input)
        try:
            await self._generate(execution, model, signal)
            if self._messages.require_claim(claim).delivery.pause_mode:
                return self._messages.controls.suspend(claim, execution.head, execution.state)
            return self._messages.complete(
                claim,
                execution.state.reply if claim.turn.message.kind == MessageKind.REQUEST else None,
                expected_head=execution.head,
                allow_large_reply=bool(
                    execution.claim.tool_policy and execution.claim.tool_policy.supports_large_reply
                ),
            )
        except _TurnStoppedError as stopped:
            return stopped.turn
        except _HardPauseError:
            return self._messages.controls.suspend(claim, execution.head, execution.state)
        except asyncio.CancelledError:
            try:
                self._messages.abort_claim(claim, expected_head=execution.head)
            except CoreError as exc:
                if exc.code not in ("STALE_AGENT_RUN", "STALE_DELIVERY"):
                    raise
            raise
        except (CoreError, ModelError) as exc:
            if exc.code in ("STALE_AGENT_RUN", "STALE_DELIVERY"):
                raise
            current = self._messages.require_claim(claim)
            if current.delivery.pause_mode or (
                claim.checkpoint is not None
                and exc.code in ("MODEL_CONFIGURATION_UNAVAILABLE", "CONVERSATION_UNAVAILABLE")
            ):
                return self._messages.controls.suspend(
                    claim, execution.head, execution.state, reason=exc.code
                )
            return self._messages.fail(
                claim,
                exc.code,
                expected_head=execution.head,
                diagnostic="".join(traceback.TracebackException.from_exception(exc).format()),
            )

    async def _generate(self, execution: _Execution, model: ToolModel, signal: TurnSignal) -> None:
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
            previous_text = await self._resume_tool_batch(execution, signal, previous_text)
        elif state.iterations and policy:
            batch = self._ledger.batch(claim, state.iterations)
            if batch and not any(
                isinstance(x, ToolCall) and x.call_id == batch[0].call.call_id
                for x in state.active_inputs
            ):
                previous_text = await self._legacy_result(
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
                self._ledger,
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
                    previous_text = await self._resume_tool_batch(execution, signal, previous_text)
                    continue
                answer = receipt.text
            if isinstance(answer, str):
                require_conversation(self._abilities, claim, request.model)
                state.reply = answer
                return
            previous_text = await self._legacy_result(
                execution, signal, answer, tools, previous_text
            )

    async def _legacy_result(
        self,
        execution: _Execution,
        signal: TurnSignal,
        answer: ToolCall,
        tools: tuple[BoundTool, ...],
        previous_text: str,
    ) -> str:
        tool = next((item for item in tools if item.name == answer.name), None)
        if tool is None:
            raise CoreError("ABILITY_DENIED", "模型请求了未获授的工具")
        result = await self._tool(execution, signal, tool, answer, previous_text)
        if isinstance(result, TurnCompletion):
            execution.state.reply = result.text
        else:
            execution.state.inputs.extend(model_pair(self._db, execution.claim, answer, result))
        return answer.visible_text if answer.visible_text.strip() else previous_text

    async def _resume_tool_batch(
        self, execution: _Execution, signal: TurnSignal, previous_text: str
    ) -> str:
        claim, state = execution.claim, execution.state
        batch = self._ledger.batch(claim, state.iterations)
        adopted = {item.call_id for item in state.active_inputs if isinstance(item, ToolCall)}
        if not batch or batch[0].call.call_id in adopted:
            return previous_text
        calls: list[ToolCall] = []
        results: list[ToolResult] = []
        for item in batch:
            if self._messages.require_claim(claim).delivery.pause_mode:
                return previous_text
            value = item.value
            if item.state == "returned":
                self._adopt_tool(execution, item)
            else:
                value = await self._run_logical_tool(execution, signal, item, previous_text)
            call, result = model_pair(self._db, claim, item.call, value)
            calls.append(call)
            results.append(result)
            if item.call.visible_text.strip():
                previous_text = item.call.visible_text
        state.inputs.extend(calls)
        state.inputs.extend(results)
        return previous_text

    async def _run_logical_tool(
        self, execution: _Execution, signal: TurnSignal, item: LogicalToolCall, previous_text: str
    ) -> JsonValue:
        claim, call = execution.claim, item.call
        error: str | None
        if item.state == "running":
            error = "TOOL_INTERRUPTED"
            value: JsonValue = {"error": error, "effect": "unknown"}
            return self._settle_managed_tool(execution, item, value, error)
        invocation = None
        error = None
        try:
            invocation = resolve_invocation(self._abilities, claim, item)
            if invocation.ref == END_TASK:
                self._complete_from_tool(execution, item, invocation, previous_text)
        except CoreError as exc:
            invocation = None
            error = exc.code
        prepared = None
        if invocation is not None and needs_input(invocation.ref, self._abilities):
            prepared, error = await self._prepare_tool_input(execution, signal, item, invocation)
        approval = prepared if isinstance(prepared, (DirectPlan, ApprovedPlan)) else None
        ready = None if approval is not None else prepared
        if ready is None and error is not None:
            ready = {"error": error}
        with transaction(self._db):
            self._begin_managed_tool(execution, item)
            if invocation is not None and invocation.ref in CONFIGURATION_ACTIONS:
                try:
                    ready = update_default_tools(self._abilities, claim, item, invocation)
                except CoreError as exc:
                    error, ready = exc.code, {"error": exc.code}
            if ready is not None:
                self._record_tool_result(execution, item, ready, error)
                return ready
        assert invocation is not None
        address = ManagedCallAddress.claimed(
            claim, item.step, item.position, invocation.declaration.binding_id
        )

        async def dispatch() -> tuple[ToolOutcome, CompletionCall | None]:
            with self.completions.track(address, claim, invocation) as completion:
                result = await invocation.execute(
                    self._abilities,
                    claim,
                    address,
                    approval,
                    call.call_id,
                    lambda: self._authorize(claim, invocation),
                )
                return result, completion

        token = self._current.set(_ActiveCall(claim, call.visible_text, previous_text, address))
        try:
            result, completion = await signal.work(dispatch())
            if isinstance(result, TurnCompletion):
                raise CoreError("INVALID_TOOL_OUTPUT", "受管工具返回了轮次终止指令")
            value = result
            if isinstance(value, dict) and value.get("effect") == "unknown":
                error = "TOOL_EFFECT_UNKNOWN"
            elif (
                isinstance(value, dict)
                and value.get("effect") == "none"
                and isinstance(value.get("error"), str)
            ):
                error = value["error"]
            if error is None and completion is not None and completion.requested:
                self._complete_from_tool(
                    execution, item, invocation, previous_text, completion=completion, value=value
                )
        except _HardPauseError:
            error = "TOOL_INTERRUPTED"
            self._settle_managed_tool(execution, item, {"error": error, "effect": "unknown"}, error)
            raise
        except CoreError as exc:
            if exc.code in ("STALE_AGENT_RUN", "STALE_DELIVERY"):
                raise
            error = exc.code
            value = (
                {"error": error, "effect": "unknown"}
                if exc.effect_unknown or error == "TOOL_EFFECT_UNKNOWN"
                else {"error": error}
            )
        finally:
            self._current.reset(token)
        return self._settle_managed_tool(execution, item, value, error)

    def _authorize(self, claim: DeliveryClaim, invocation: ManagedInvocation) -> None:
        self._messages.require_claim(claim)
        invocation.authorize(self._abilities, claim)

    def _begin_managed_tool(self, execution: _Execution, item: LogicalToolCall) -> None:
        self._ledger.start(execution.claim, item)
        execution.state.waiting_id = None
        self._step(execution, "tool_requested", call_id=item.call.call_id, tool_name=item.call.name)

    def _complete_from_tool(
        self,
        execution: _Execution,
        item: LogicalToolCall,
        invocation: ManagedInvocation,
        previous_text: str,
        *,
        completion: CompletionCall | None = None,
        value: JsonValue = None,
    ) -> None:
        claim = execution.claim
        summary = completion.summary if completion else invocation.arguments.get("summary")
        assert summary is None or isinstance(summary, str)
        text = completion_text(item.call.visible_text, summary, previous_text)
        head = execution.head

        def record() -> None:
            if completion is None:
                self._authorize(claim, invocation)
                self._begin_managed_tool(execution, item)
            else:
                self.completions.authorize(completion)
            result = {"response": text} if completion is None else value
            self._ledger.finish(claim, item, result, None, ends_turn=True)
            self._adopt_tool(execution, item)

        try:
            turn = self._messages.complete(
                claim,
                text if claim.turn.message.kind == MessageKind.REQUEST else None,
                expected_head=head,
                before_settle=record,
            )
        except CoreError:
            execution.head = head
            raise
        raise _TurnStoppedError(turn)

    async def _prepare_tool_input(
        self,
        execution: _Execution,
        signal: TurnSignal,
        item: LogicalToolCall,
        invocation: ManagedInvocation,
    ) -> tuple[dict[str, JsonValue] | ExecutionPlan | None, str | None]:
        claim = execution.claim
        waits = self._messages.human_inputs
        try:
            prepared = await signal.work(
                prepare_input(
                    claim,
                    invocation,
                    item,
                    execution.human_input,
                    waits,
                    self._abilities,
                    lambda: self._authorize(claim, invocation),
                )
            )
            if self._messages.require_claim(claim).delivery.pause_mode:
                raise _HardPauseError
            self._authorize(claim, invocation)
        except CoreError as exc:
            if exc.code in ("STALE_AGENT_RUN", "STALE_DELIVERY"):
                raise
            if self._messages.require_claim(claim).delivery.pause_mode:
                raise _HardPauseError from exc
            if exc.effect_unknown or exc.code == "TOOL_EFFECT_UNKNOWN":
                return {"effect": "unknown", "error": exc.code}, exc.code
            if exc.code in ("INVALID_ARGUMENT", "INVALID_TOOL_JSON", "TOOL_PAYLOAD_TOO_LARGE"):
                return None, "INVALID_TOOL_ARGUMENTS"
            return None, exc.code
        if not isinstance(prepared, InputRequest):
            if isinstance(prepared, dict) and prepared.get("effect") == "none":
                return prepared, prepared["error"]
            return prepared, None
        try:
            turn = waits.wait(
                claim,
                item.step,
                item.position,
                invocation.declaration.binding_id,
                execution.head,
                execution.state,
                kind=prepared.kind,
                prompt=prepared.prompt,
            )
        except CoreError as exc:
            if exc.code in ("INVALID_ARGUMENT", "INVALID_TOOL_JSON", "TOOL_PAYLOAD_TOO_LARGE"):
                return None, "INVALID_TOOL_ARGUMENTS"
            raise
        raise _TurnStoppedError(turn)

    def _settle_managed_tool(
        self, execution: _Execution, item: LogicalToolCall, value: JsonValue, error: str | None
    ) -> JsonValue:
        if item.state == "running":
            value = self._ledger.interrupt(execution.claim, item)
        else:
            with transaction(self._db):
                committed = effect_receipt(
                    self._db,
                    execution.claim.turn.turn_id,
                    item.step,
                    item.position,
                )
                if committed is not None:
                    value, error = committed, None
                self._ledger.finish(execution.claim, item, value, error)
        self._adopt_tool(execution, item)
        return value

    def _record_tool_result(
        self, execution: _Execution, item: LogicalToolCall, value: JsonValue, error: str | None
    ) -> None:
        self._ledger.finish(execution.claim, item, value, error)
        self._adopt_tool(execution, item)

    def _adopt_tool(self, execution: _Execution, item: LogicalToolCall) -> None:
        if self._messages.require_claim(execution.claim).delivery.pause_mode:
            raise _HardPauseError
        execution.head = self._ledger.adopt(self._chains, execution.claim, item, execution.head)

    async def _tool(
        self,
        execution: _Execution,
        signal: TurnSignal,
        tool: BoundTool,
        answer: ToolCall,
        previous_text: str,
    ) -> JsonValue | TurnCompletion:
        claim = execution.claim
        (item,) = self._ledger.batch(claim, execution.state.iterations)
        if item.state == "returned":
            self._adopt_tool(execution, item)
            if item.ends_turn:
                assert isinstance(item.value, dict) and isinstance(item.value["response"], str)
                return TurnCompletion(item.value["response"])
            return item.value
        if item.state == "running":
            return self._settle_managed_tool(
                execution,
                item,
                {"error": "TOOL_INTERRUPTED", "effect": "unknown"},
                "TOOL_INTERRUPTED",
            )
        with transaction(self._db):
            self._begin_managed_tool(execution, item)
        token = self._current.set(_ActiveCall(claim, answer.visible_text, previous_text))
        try:
            result = await signal.work(self._abilities.execute(claim.run, tool, answer.arguments))
        except _HardPauseError:
            self._settle_managed_tool(
                execution,
                item,
                {"error": "TOOL_INTERRUPTED", "effect": "unknown"},
                "TOOL_INTERRUPTED",
            )
            raise
        finally:
            self._current.reset(token)
        if isinstance(result, TurnCompletion):
            self._ledger.finish(claim, item, {"response": result.text}, None, ends_turn=True)
            self._adopt_tool(execution, item)
        else:
            self._settle_managed_tool(execution, item, result, None)
        return result

    def _step(self, execution: _Execution, kind: StepKind, **fields: str | None) -> None:
        execution.head = self._chains.step(
            execution.claim, kind, expected_head=execution.head, **fields
        )
