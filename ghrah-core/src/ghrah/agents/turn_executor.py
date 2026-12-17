"""Core 的结构化模型与工具循环，不依赖具体模型后端。"""

import asyncio
import sqlite3
import traceback
from contextvars import ContextVar
from dataclasses import dataclass, replace
from typing import Protocol
from uuid import uuid4

from ghrah.ability.access import AbilityAccess
from ghrah.ability.records import BoundTool, JsonValue, ToolRef
from ghrah.ability.system_entries import CONFIGURATION_ACTIONS, END_TASK
from ghrah.agents.action_chain import StepKind
from ghrah.agents.branch_compaction import BranchCompactions
from ghrah.agents.branch_tools import resolve_branch_tools
from ghrah.agents.directory import AgentRun
from ghrah.agents.managed_effects import ManagedCallAddress
from ghrah.agents.managed_input import HumanInputPort, InputRequest, needs_input, prepare_input
from ghrah.agents.managed_tools import (
    LogicalToolCall,
    ManagedToolLedger,
)
from ghrah.agents.model_usage import MeteredReply, ModelUsage
from ghrah.agents.skill_catalog import bound_skills_message
from ghrah.agents.termination import TurnCompletion, completion_text
from ghrah.agents.tool_approval import ApprovedPlan
from ghrah.agents.tool_invocation import ManagedInvocation, resolve_invocation
from ghrah.agents.turn_actions import update_default_tools
from ghrah.agents.turn_budget import TurnBudget
from ghrah.agents.turn_contracts import TurnToolPolicy
from ghrah.agents.turn_signal import HardPauseError as _HardPauseError
from ghrah.agents.turn_signal import TurnSignal as TurnSignal
from ghrah.agents.turn_state import ExecutionCheckpoint
from ghrah.agents.turn_state import ModelInput as ModelInput
from ghrah.agents.turn_state import ToolCall as ToolCall
from ghrah.agents.turn_state import ToolResult as ToolResult
from ghrah.chat.actor import Message, ModelError
from ghrah.communication.managed_messages import effect_receipt
from ghrah.communication.records import DeliveryClaim, MessageKind, TurnRecord
from ghrah.communication.service import MessageService
from ghrah.errors import CoreError
from ghrah.persistence.database import transaction
from ghrah.validation import identifier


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
        execution = _Execution(
            claim, self._state(claim), self._chains.head(claim.turn), human_input
        )
        try:
            await self._generate(execution, model, signal)
            if self._messages.require_claim(claim).delivery.pause_mode:
                return self._messages.controls.suspend(claim, execution.head, execution.state)
            return self._messages.complete(
                claim,
                execution.state.reply if claim.turn.message.kind == MessageKind.REQUEST else None,
                expected_head=execution.head,
                allow_large_reply=getattr(model, "supports_large_reply", False) is True,
            )
        except _TurnStoppedError as stopped:
            return stopped.turn
        except _HardPauseError:
            return self._messages.controls.suspend(claim, execution.head, execution.state)
        except asyncio.CancelledError:
            try:
                self._messages.abort_claim(claim)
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

    def _state(self, claim: DeliveryClaim) -> ExecutionCheckpoint:
        if claim.checkpoint is not None:
            return ExecutionCheckpoint.decode(claim.checkpoint)
        config = claim.configuration.configuration
        inputs: list[ModelInput] = (
            [Message("system", config.system_prompt)] if config.system_prompt else []
        )
        start = len(inputs)
        inputs.extend(self._messages.context(claim))
        history = (start, len(inputs))
        inputs.append(claim.turn.message.prompt())
        return ExecutionCheckpoint(
            inputs, endpoint_revision=claim.endpoint_revision, uncompressed_history=history
        )

    def _refresh_tool_policy(self, execution: _Execution, model: ToolModel) -> None:
        """每次模型调用前直接从实例成员池重建声明与可达范围。"""
        claim = execution.claim
        original = claim.tool_policy
        if original is None:
            return
        current = resolve_branch_tools(
            self._abilities, claim.run.agent_id, claim.configuration.configuration
        )
        managed_mode = getattr(model, "managed_tool_calls", False) is True
        supports = getattr(model, "supports_tool_calls", False) is True
        selected = current.managed if managed_mode else current.legacy
        allowed = supports if managed_mode else True
        if (
            managed_mode
            and original.supports_tool_calls not in (None, supports)
            or managed_mode
            and selected
            and not supports
        ):
            raise CoreError("MODEL_CONFIGURATION_UNAVAILABLE", "模型端点的工具能力与领取时不一致")
        exclusive = original.exclusive or bool(selected)
        conversation = tuple(
            ref
            for ref in self._abilities.granted_members(claim.run.agent_id)
            if self._abilities.conversation_available(ref)
        )
        execution.claim = replace(
            claim,
            tool_policy=original.model_copy(
                update={
                    "conversation": conversation,
                    "managed": current.managed if exclusive and allowed else (),
                    "legacy": current.legacy if exclusive and allowed else (),
                    "direct_targets": current.direct_targets if exclusive and allowed else (),
                    "on_demand_targets": current.on_demand_targets
                    if exclusive and allowed and current.managed
                    else (),
                }
            ),
        )

    async def _generate(self, execution: _Execution, model: ToolModel, signal: TurnSignal) -> None:
        claim, state = execution.claim, execution.state
        prepare = getattr(model, "prepare", None)
        managed = getattr(model, "managed_tool_calls", False) is True
        if callable(prepare):
            state.endpoint_revision = await signal.work(prepare(state.endpoint_revision))
        self._refresh_tool_policy(execution, model)
        claim = execution.claim
        policy = claim.tool_policy
        tools = (policy.managed if managed else policy.legacy) if policy is not None else ()
        if claim.checkpoint is not None and not tools:
            self._require_conversation(claim, model)
        if self._messages.require_claim(claim).delivery.pause_mode:
            return
        previous_text = next(
            (
                item.visible_text
                for item in reversed(state.inputs)
                if isinstance(item, ToolCall) and item.visible_text.strip()
            ),
            "",
        )
        if managed:
            previous_text = await self._resume_tool_batch(execution, signal, previous_text)
        seen = {item.call_id for item in state.inputs if isinstance(item, ToolCall)}
        budget = claim.configuration.configuration.max_iterations
        while state.reply is None and not self._messages.require_claim(claim).delivery.pause_mode:
            if budget >= 0 and state.iterations >= budget:
                raise CoreError("TURN_BUDGET_EXHAUSTED", "轮次已用尽迭代预算")
            self._refresh_tool_policy(execution, model)
            policy = execution.claim.tool_policy
            tools = (policy.managed if managed else policy.legacy) if policy is not None else ()
            call_id = uuid4().hex
            reminder = bound_skills_message(self._abilities, claim.run.agent_id)
            requested = (*state.inputs, reminder) if reminder is not None else tuple(state.inputs)
            if managed or (state.iterations == 0 and not tools):
                await self._budget.prepare(
                    execution, model, signal, tools, call_id, managed=managed, reminder=reminder
                )
                if self._messages.require_claim(claim).delivery.pause_mode:
                    return
            self._step(execution, "model_requested", call_id=call_id)
            try:
                answer = await signal.work(_model_step(model, requested, tools, call_id))
            except ModelError as exc:
                self._step(execution, "model_replied", call_id=call_id, error_code=exc.code)
                raise
            state.iterations += 1
            receipt = answer if isinstance(answer, MeteredReply) else None
            execution.head = self._usage.record_reply(
                self._chains, claim, execution.head, answer, call_id
            )
            if receipt:
                if receipt.error is not None:
                    error = ModelError(receipt.error)
                    if receipt.diagnostic:
                        error.add_note(receipt.diagnostic)
                    raise error
                if receipt.tool_calls:
                    if not managed or not tools:
                        raise CoreError("ABILITY_DENIED", "模型未获得受管工具声明")
                    self._plan_tool_batch(execution, receipt.tool_calls, tools, seen)
                    previous_text = await self._resume_tool_batch(execution, signal, previous_text)
                    continue
                answer = receipt.text
            if isinstance(answer, str):
                self._require_conversation(claim, model)
                state.reply = answer
                return
            if (
                managed
                or not isinstance(answer, ToolCall)
                or not isinstance(answer.visible_text, str)
            ):
                raise CoreError("INVALID_MODEL_OUTPUT", "模型返回了无效的轮次动作")
            identifier(answer.call_id, "工具调用标识")
            if answer.call_id in seen:
                raise CoreError("INVALID_TOOL_SEQUENCE", "工具调用标识重复")
            tool = next((item for item in tools if item.name == answer.name), None)
            if tool is None:
                raise CoreError("ABILITY_DENIED", "模型请求了未获授的工具")
            result = await self._tool(execution, signal, tool, answer, previous_text)
            if isinstance(result, TurnCompletion):
                state.reply = result.text
                return
            if answer.visible_text.strip():
                previous_text = answer.visible_text
            seen.add(answer.call_id)
            state.inputs.extend((answer, ToolResult(answer.call_id, result)))

    def _plan_tool_batch(
        self,
        execution: _Execution,
        calls: tuple[ToolCall, ...],
        tools: tuple[BoundTool, ...],
        seen: set[str],
    ) -> None:
        ids = {call.call_id for call in calls}
        if len(ids) != len(calls) or ids & seen:
            raise CoreError("INVALID_TOOL_SEQUENCE", "工具调用标识重复")
        for call in calls:
            identifier(call.call_id, "工具调用标识")
        self._ledger.plan(
            execution.claim,
            execution.state.iterations,
            calls,
            tools,
            execution.state.endpoint_revision,
        )
        seen.update(ids)

    async def _resume_tool_batch(
        self, execution: _Execution, signal: TurnSignal, previous_text: str
    ) -> str:
        claim, state = execution.claim, execution.state
        batch = self._ledger.batch(claim, state.iterations)
        adopted = {item.call_id for item in state.inputs if isinstance(item, ToolCall)}
        if not batch or batch[0].call.call_id in adopted:
            return previous_text
        results: list[ToolResult] = []
        for item in batch:
            if self._messages.require_claim(claim).delivery.pause_mode:
                return previous_text
            value = item.value
            if item.state != "returned":
                value = await self._run_logical_tool(execution, signal, item, previous_text)
            results.append(ToolResult(item.call.call_id, value))
            if item.call.visible_text.strip():
                previous_text = item.call.visible_text
        state.inputs.extend(item.call for item in batch)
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
        approval = prepared if isinstance(prepared, ApprovedPlan) else None
        ready = {"error": error} if error is not None else prepared if approval is None else None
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
        token = self._current.set(_ActiveCall(claim, call.visible_text, previous_text, address))
        try:
            result = await signal.work(
                invocation.execute(
                    self._abilities,
                    claim,
                    address,
                    approval,
                    call.call_id,
                    lambda: self._authorize(claim, invocation),
                )
            )
            if isinstance(result, TurnCompletion):
                raise CoreError("INVALID_TOOL_OUTPUT", "受管工具返回了轮次终止指令")
            value = result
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
        self._step(execution, "tool_requested", call_id=item.call.call_id, tool_name=item.call.name)

    def _complete_from_tool(
        self,
        execution: _Execution,
        item: LogicalToolCall,
        invocation: ManagedInvocation,
        previous_text: str,
    ) -> None:
        claim = execution.claim
        summary = invocation.arguments.get("summary")
        assert summary is None or isinstance(summary, str)
        text = completion_text(item.call.visible_text, summary, previous_text)
        head = execution.head

        def record() -> None:
            self._authorize(claim, invocation)
            self._begin_managed_tool(execution, item)
            self._record_tool_result(execution, item, {"response": text}, None)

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
    ) -> tuple[dict[str, JsonValue] | ApprovedPlan | None, str | None]:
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
            if exc.code in ("INVALID_ARGUMENT", "INVALID_TOOL_JSON", "TOOL_PAYLOAD_TOO_LARGE"):
                return None, "INVALID_TOOL_ARGUMENTS"
            return None, exc.code
        if not isinstance(prepared, InputRequest):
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
        with transaction(self._db):
            committed = effect_receipt(
                self._db,
                execution.claim.turn.turn_id,
                item.step,
                item.position,
            )
            if committed is not None:
                value, error = committed, None
            self._record_tool_result(execution, item, value, error)
        return value

    def _record_tool_result(
        self, execution: _Execution, item: LogicalToolCall, value: JsonValue, error: str | None
    ) -> None:
        self._ledger.finish(execution.claim, item, value, error)
        execution.head = self._chains.step(
            execution.claim,
            "tool_returned",
            expected_head=execution.head,
            call_id=item.call.call_id,
            tool_name=item.call.name,
            error_code=error,
        )

    async def _tool(
        self,
        execution: _Execution,
        signal: TurnSignal,
        tool: BoundTool,
        answer: ToolCall,
        previous_text: str,
    ) -> JsonValue | TurnCompletion:
        claim = execution.claim
        self._step(execution, "tool_requested", call_id=answer.call_id, tool_name=answer.name)
        token = self._current.set(_ActiveCall(claim, answer.visible_text, previous_text))
        try:
            result = await signal.work(self._abilities.execute(claim.run, tool, answer.arguments))
        except _HardPauseError:
            self._step(
                execution,
                "tool_returned",
                call_id=answer.call_id,
                tool_name=answer.name,
                error_code="TOOL_INTERRUPTED",
            )
            execution.state.inputs.extend(
                (
                    answer,
                    ToolResult(answer.call_id, {"error": "TOOL_INTERRUPTED", "effect": "unknown"}),
                )
            )
            raise
        finally:
            self._current.reset(token)
        self._step(execution, "tool_returned", call_id=answer.call_id, tool_name=answer.name)
        return result

    def _step(self, execution: _Execution, kind: StepKind, **fields: str | None) -> None:
        execution.head = self._chains.step(
            execution.claim, kind, expected_head=execution.head, **fields
        )

    def _require_conversation(self, claim: DeliveryClaim, model: ToolModel) -> None:
        policy = claim.tool_policy
        allowed = (
            self._abilities.allows_conversation(claim.run)
            if policy is None
            else any(
                self._abilities.conversation_available(ref)
                and self._abilities.explain(claim.run.agent_id, ref).allowed
                for ref in policy.conversation
            )
        )
        if getattr(model, "supports_conversation", False) is not True or not allowed:
            raise CoreError("CONVERSATION_UNAVAILABLE", "当前轮次未启用纯文本对话")


async def _model_step(
    model: ToolModel, inputs: tuple[ModelInput, ...], tools: tuple[BoundTool, ...], call_id: str
) -> str | ToolCall | MeteredReply:
    try:
        step_for_turn = getattr(model, "step_for_turn", None)
        if callable(step_for_turn):
            return await step_for_turn(inputs, tools, call_id)
        return await model.step(inputs, tools)
    except ModelError:
        raise
    except Exception as exc:
        raise ModelError("MODEL_FAILED") from exc
