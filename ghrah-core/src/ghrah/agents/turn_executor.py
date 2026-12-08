"""Core 的结构化模型与工具循环，不依赖具体模型后端。"""

import asyncio
import sqlite3
from collections.abc import Coroutine
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any, Protocol
from uuid import uuid4

from ghrah.ability.access import AbilityAccess
from ghrah.ability.records import BoundTool, JsonValue
from ghrah.agents.action_chain import StepKind
from ghrah.agents.ask import ASK
from ghrah.agents.directory import AgentRun
from ghrah.agents.managed_compaction import HistoryPrefix, compress_managed_history
from ghrah.agents.managed_effects import ManagedCallAddress
from ghrah.agents.managed_input import HumanInputPort, InputRequest, prepare_input
from ghrah.agents.managed_tools import (
    LogicalToolCall,
    ManagedToolLedger,
    managed_tool_error,
    managed_tools,
)
from ghrah.agents.model_usage import MeteredReply, ModelUsage
from ghrah.agents.termination import TurnCompletion
from ghrah.agents.turn_state import ExecutionCheckpoint
from ghrah.agents.turn_state import ModelInput as ModelInput
from ghrah.agents.turn_state import ToolCall as ToolCall
from ghrah.agents.turn_state import ToolResult as ToolResult
from ghrah.agents.workspace_write import WORKSPACE_WRITE
from ghrah.chat.actor import Message, ModelError
from ghrah.communication.managed_messages import effect_receipt
from ghrah.communication.records import DeliveryClaim, MessageKind, TurnRecord
from ghrah.communication.service import MessageService
from ghrah.errors import CoreError
from ghrah.persistence.database import transaction
from ghrah.validation import identifier

MAX_TOOL_CALLS = 8
_COMPACTION_WATERMARK = 85


class _HardPauseError(Exception):
    pass


class _WaitingForInputError(Exception):
    def __init__(self, turn: TurnRecord) -> None:
        self.turn = turn


class TurnSignal:
    """硬暂停只取消该领取的在途调用，Runner 继续负责保存检查点。"""

    def __init__(self) -> None:
        self._call: asyncio.Task[Any] | None = None
        self._hard = False

    def hard_pause(self) -> None:
        """标记硬暂停并取消本次领取当前的在途工作。"""
        if not self._hard:
            self._hard = True
            if self._call is not None:
                self._call.cancel()

    async def work[T](self, operation: Coroutine[Any, Any, T]) -> T:
        """让执行任务和可被精确取消的外部调用拥有不同生命周期。"""
        self._call = task = asyncio.create_task(operation)
        if self._hard:
            task.cancel()
        try:
            return await task
        except asyncio.CancelledError as exc:
            parent = asyncio.current_task()
            if self._hard and parent is not None and not parent.cancelling():
                raise _HardPauseError from exc
            raise
        finally:
            self._call = None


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
    ) -> None:
        self._db = db
        self._ledger = ManagedToolLedger(db)
        self._messages = messages
        self._chains = messages.action_chains
        self._abilities = abilities
        self._usage = usage
        self._current: ContextVar[_ActiveCall | None] = ContextVar("ability_call", default=None)

    def active_session(self, run: AgentRun) -> str | None:
        """返回当前调用任务的有效轮次会话。"""
        current = self._current.get()
        if current is None or current.claim.run != run:
            return None
        return self._messages.require_claim(current.claim).delivery.session_id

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
            )
        except _WaitingForInputError as waiting:
            return waiting.turn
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
            return self._messages.fail(claim, exc.code, expected_head=execution.head)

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
        return ExecutionCheckpoint(inputs, uncompressed_history=history)

    async def _generate(self, execution: _Execution, model: ToolModel, signal: TurnSignal) -> None:
        claim, state = execution.claim, execution.state
        prepare = getattr(model, "prepare", None)
        if claim.checkpoint is not None and not self._abilities.tools(claim.run):
            self._require_conversation(claim, model)
        if self._messages.require_claim(claim).delivery.pause_mode:
            return
        if callable(prepare):
            state.endpoint_revision = await signal.work(prepare(state.endpoint_revision))
        previous_text = next(
            (
                item.visible_text
                for item in reversed(state.inputs)
                if isinstance(item, ToolCall) and item.visible_text.strip()
            ),
            "",
        )
        managed = getattr(model, "managed_tool_calls", False) is True
        if managed:
            previous_text = await self._resume_tool_batch(execution, signal, previous_text)
        seen = {item.call_id for item in state.inputs if isinstance(item, ToolCall)}
        budget = claim.configuration.configuration.max_iterations
        while state.reply is None and not self._messages.require_claim(claim).delivery.pause_mode:
            if budget >= 0 and state.iterations >= budget:
                raise CoreError("TURN_BUDGET_EXHAUSTED", "轮次已用尽迭代预算")
            if managed:
                tools = (
                    managed_tools(self._abilities, claim)
                    if getattr(model, "supports_tool_calls", False) is True
                    else ()
                )
            else:
                tools = self._abilities.tools(claim.run) if claim.turn.delivery.exclusive else ()
            call_id = uuid4().hex
            if managed:
                await self._prepare_managed_budget(execution, model, signal, tools, call_id)
                if self._messages.require_claim(claim).delivery.pause_mode:
                    return
            self._step(execution, "model_requested", call_id=call_id)
            answer = await signal.work(_model_step(model, tuple(state.inputs), tools, call_id))
            state.iterations += 1
            receipt = answer if isinstance(answer, MeteredReply) else None
            if receipt:
                self._usage.record(claim, receipt)
            self._step(execution, "model_replied", call_id=receipt.call_id if receipt else call_id)
            if receipt:
                if receipt.error is not None:
                    raise ModelError(receipt.error)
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
            if answer.call_id in seen or len(seen) >= MAX_TOOL_CALLS:
                raise CoreError("INVALID_TOOL_SEQUENCE", "工具调用标识重复或超出轮次预算")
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

    async def _prepare_managed_budget(
        self,
        execution: _Execution,
        model: ToolModel,
        signal: TurnSignal,
        tools: tuple[BoundTool, ...],
        call_id: str,
    ) -> None:
        claim, state = execution.claim, execution.state
        measure = getattr(model, "measure_input", None)
        if not callable(measure):
            return
        budget = measure(tuple(state.inputs), tools, call_id)
        for_compaction = getattr(model, "for_compaction", None)
        history = state.uncompressed_history
        if (
            history is not None
            and callable(for_compaction)
            and budget.near_limit(_COMPACTION_WATERMARK)
            and (tools or any(isinstance(item, ToolCall) for item in state.inputs))
        ):
            candidate = await signal.work(
                compress_managed_history(
                    claim,
                    HistoryPrefix(*history),
                    state.inputs,
                    for_compaction(claim.configuration.configuration.model_endpoint),
                    state.endpoint_revision,
                    self._usage,
                )
            )
            state.uncompressed_history = None
            if candidate is not None:
                revised = measure(candidate, tools, call_id)
                if (
                    revised.encoded_bytes < budget.encoded_bytes
                    and revised.fits_ipc
                    and revised.fits_model_context is not False
                ):
                    state.inputs = list(candidate)
                    budget = revised
        if self._messages.require_claim(claim).delivery.pause_mode:
            return
        if not budget.fits_ipc:
            raise ModelError("MODEL_INPUT_TOO_LARGE")
        if budget.fits_model_context is False:
            raise ModelError("MODEL_CONTEXT_BUDGET_EXCEEDED")

    def _plan_tool_batch(
        self,
        execution: _Execution,
        calls: tuple[ToolCall, ...],
        tools: tuple[BoundTool, ...],
        seen: set[str],
    ) -> None:
        ids = {call.call_id for call in calls}
        if len(ids) != len(calls) or ids & seen or len(seen) + len(ids) > MAX_TOOL_CALLS:
            raise CoreError("INVALID_TOOL_SEQUENCE", "工具调用标识重复或超出轮次预算")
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
        tool = self._live_tool(claim, call.name)
        error = managed_tool_error(item, tool)
        answer = None
        if error is None and tool is not None and tool.ref in (ASK, WORKSPACE_WRITE):
            answer, error = await self._prepare_tool_input(execution, signal, item, tool)
        ready = {"error": error} if error is not None else answer
        with transaction(self._db):
            self._ledger.start(claim, item)
            execution.head = self._chains.step(
                claim,
                "tool_requested",
                expected_head=execution.head,
                call_id=call.call_id,
                tool_name=call.name,
            )
            if ready is not None:
                self._record_tool_result(execution, item, ready, error)
                return ready
        assert tool is not None
        address = ManagedCallAddress.claimed(claim, item.step, item.position, tool.binding_id)
        token = self._current.set(_ActiveCall(claim, call.visible_text, previous_text, address))
        try:
            result = await signal.work(self._invoke_managed_tool(claim, tool, call))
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
                if error == "TOOL_EFFECT_UNKNOWN"
                else {"error": error}
            )
        finally:
            self._current.reset(token)
        return self._settle_managed_tool(execution, item, value, error)

    def _live_tool(self, claim: DeliveryClaim, name: str) -> BoundTool | None:
        return next(
            (tool for tool in managed_tools(self._abilities, claim) if tool.name == name), None
        )

    async def _prepare_tool_input(
        self, execution: _Execution, signal: TurnSignal, item: LogicalToolCall, tool: BoundTool
    ) -> tuple[dict[str, JsonValue] | None, str | None]:
        claim = execution.claim
        waits = self._messages.human_inputs
        try:
            prepared = await signal.work(
                prepare_input(claim, tool, item, execution.human_input, waits, self._abilities)
            )
        except CoreError as exc:
            if exc.code in ("STALE_AGENT_RUN", "STALE_DELIVERY"):
                raise
            if self._messages.require_claim(claim).delivery.pause_mode:
                raise _HardPauseError from exc
            if exc.code in ("INVALID_ARGUMENT", "INVALID_TOOL_JSON", "TOOL_PAYLOAD_TOO_LARGE"):
                return None, "INVALID_TOOL_ARGUMENTS"
            return None, exc.code
        if self._messages.require_claim(claim).delivery.pause_mode:
            raise _HardPauseError
        if managed_tool_error(item, self._live_tool(claim, item.call.name)) is not None:
            return None, "ABILITY_DENIED"
        if not isinstance(prepared, InputRequest):
            return prepared, None
        try:
            turn = waits.wait(
                claim,
                item.step,
                item.position,
                tool.binding_id,
                execution.head,
                execution.state,
                kind=prepared.kind,
                prompt=prepared.prompt,
            )
        except CoreError as exc:
            if exc.code in ("INVALID_ARGUMENT", "INVALID_TOOL_JSON", "TOOL_PAYLOAD_TOO_LARGE"):
                return None, "INVALID_TOOL_ARGUMENTS"
            raise
        raise _WaitingForInputError(turn)

    async def _invoke_managed_tool(
        self, claim: DeliveryClaim, tool: BoundTool, call: ToolCall
    ) -> JsonValue | TurnCompletion:
        self._messages.require_claim(claim)
        return await self._abilities.execute(claim.run, tool, call.arguments, managed=True)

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
        if getattr(model, "supports_conversation", False) is not True or not (
            self._abilities.allows_conversation(claim.run)
        ):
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
