"""Core 的结构化模型与工具循环，不依赖具体模型后端。"""

import asyncio
from collections.abc import Callable, Coroutine
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any, Protocol
from uuid import uuid4

from ghrah.ability.access import AbilityAccess
from ghrah.ability.records import BoundTool, JsonValue
from ghrah.agents.action_chain import StepKind
from ghrah.agents.branch_compaction import BranchCompactions
from ghrah.agents.directory import AgentRun
from ghrah.agents.model_usage import MeteredReply, ModelUsage
from ghrah.agents.termination import TurnCompletion
from ghrah.agents.turn_contracts import ModelInputBudget
from ghrah.agents.turn_state import ExecutionCheckpoint
from ghrah.agents.turn_state import ModelInput as ModelInput
from ghrah.agents.turn_state import ToolCall as ToolCall
from ghrah.agents.turn_state import ToolResult as ToolResult
from ghrah.chat.actor import Message, ModelError
from ghrah.communication.records import DeliveryClaim, MessageKind, TurnRecord
from ghrah.communication.service import MessageService
from ghrah.errors import CoreError
from ghrah.validation import identifier

MAX_TOOL_CALLS = 8
_COMPACTION_WATERMARK = 85


class _HardPauseError(Exception):
    pass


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


@dataclass(slots=True)
class _Execution:
    claim: DeliveryClaim
    state: ExecutionCheckpoint
    head: str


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
        messages: MessageService,
        abilities: AbilityAccess,
        usage: ModelUsage,
        compactions: BranchCompactions | None = None,
    ) -> None:
        self._messages = messages
        self._chains = messages.action_chains
        self._abilities = abilities
        self._usage = usage
        self._compactions = compactions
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

    async def run_next(self, run: AgentRun, model: ToolModel) -> TurnRecord | None:
        """领取并推进一个待处理轮次，调用之间重新校验领取与授权。"""
        claim = self._messages.claim(run)
        if claim is None:
            return None
        return await self.execute(claim, model, TurnSignal())

    async def execute(
        self, claim: DeliveryClaim, model: ToolModel, signal: TurnSignal
    ) -> TurnRecord:
        """推进已领取轮次，按其代次原子暂停或结算。"""
        execution = _Execution(claim, self._state(claim), self._chains.head(claim.turn))
        try:
            await self._generate(execution, model, signal)
            if self._messages.require_claim(claim).delivery.pause_mode:
                return self._messages.controls.suspend(claim, execution.head, execution.state)
            return self._messages.complete(
                claim,
                execution.state.reply if claim.turn.message.kind == MessageKind.REQUEST else None,
                expected_head=execution.head,
            )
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
        inputs.extend(self._messages.context(claim))
        inputs.append(claim.turn.message.prompt())
        return ExecutionCheckpoint(inputs)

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
        seen = {item.call_id for item in state.inputs if isinstance(item, ToolCall)}
        budget = claim.configuration.configuration.max_iterations
        while state.reply is None and not self._messages.require_claim(claim).delivery.pause_mode:
            if budget >= 0 and state.iterations >= budget:
                raise CoreError("TURN_BUDGET_EXHAUSTED", "轮次已用尽迭代预算")
            tools = self._abilities.tools(claim.run) if claim.turn.delivery.exclusive else ()
            call_id = uuid4().hex
            if state.iterations == 0 and not tools:
                await self._prepare_budget(execution, model, signal, call_id)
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
                answer = receipt.text
            if isinstance(answer, str):
                self._require_conversation(claim, model)
                state.reply = answer
                return
            if not isinstance(answer, ToolCall) or not isinstance(answer.visible_text, str):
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

    async def _prepare_budget(
        self,
        execution: _Execution,
        model: ToolModel,
        signal: TurnSignal,
        call_id: str,
    ) -> None:
        claim, state = execution.claim, execution.state
        measure = getattr(model, "measure_input", None)
        inputs = tuple(item for item in state.inputs if isinstance(item, Message))
        if not callable(measure) or len(inputs) != len(state.inputs):
            return
        budget = measure(inputs, (), call_id)
        if self._compactions is not None:
            self._messages.require_claim(claim)
            self._compactions.observations.record_budget(claim, budget)
            if budget.near_limit(_COMPACTION_WATERMARK):
                budget = await self._compact_text(
                    execution,
                    model,
                    signal,
                    inputs,
                    budget,
                    lambda value: measure(value, (), call_id),
                )
                if self._messages.require_claim(claim).delivery.pause_mode:
                    return
        if not budget.fits_ipc:
            raise ModelError("MODEL_INPUT_TOO_LARGE")
        if budget.fits_model_context is False:
            raise ModelError("MODEL_CONTEXT_BUDGET_EXCEEDED")

    async def _compact_text(
        self,
        execution: _Execution,
        model: ToolModel,
        signal: TurnSignal,
        inputs: tuple[Message, ...],
        budget: ModelInputBudget,
        measure: Callable[[tuple[Message, ...]], ModelInputBudget],
    ) -> ModelInputBudget:
        claim, state = execution.claim, execution.state
        compactions = self._compactions
        compaction_model = getattr(model, "for_compaction", None)
        if (
            compactions is None
            or claim.checkpoint is not None
            or not callable(compaction_model)
            or any(block.type != "text" for item in inputs for block in item.blocks)
        ):
            return budget
        observations = compactions.observations
        observations.record_automatic(claim, "running")
        try:
            preview = await signal.work(
                compactions.preview_for_turn(
                    claim,
                    execution.head,
                    compaction_model(claim.configuration.configuration.model_endpoint),
                    inputs,
                    state.endpoint_revision,
                )
            )
            if self._messages.require_claim(claim).delivery.pause_mode:
                return budget
            if preview is None:
                observations.record_automatic(claim, "unchanged", "NO_COMPRESSIBLE_HISTORY")
                return budget
            revised = measure(preview.inputs)
            if not revised.fits_ipc or revised.fits_model_context is False:
                observations.record_automatic(claim, "unchanged", "SUMMARY_OVER_BUDGET")
                return budget
            if revised.encoded_bytes >= budget.encoded_bytes:
                observations.record_automatic(claim, "unchanged", "SUMMARY_NOT_SHORTER")
                return budget
            head = compactions.adopt_for_turn(claim, preview, revised)
        except (CoreError, ModelError) as exc:
            if self._messages.require_claim(claim).delivery.pause_mode is None:
                observations.record_automatic(claim, "failed", exc.code)
            return budget
        if head is None:
            return budget
        execution.head = head
        state.inputs = list(preview.inputs)
        return revised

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
