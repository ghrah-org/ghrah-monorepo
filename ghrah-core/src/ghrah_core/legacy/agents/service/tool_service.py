"""回合的工具服务：续跑工具批次、管理受管调用生命周期并记录结果。"""

import sqlite3
from contextvars import ContextVar

from ghrah_core.legacy.ability.access import AbilityAccess
from ghrah_core.legacy.ability.records import BoundTool, JsonValue
from ghrah_core.legacy.ability.system_entries import CONFIGURATION_ACTIONS, END_TASK
from ghrah_core.legacy.agents.entity.directory import AgentRun
from ghrah_core.legacy.agents.entity.execution import (
    ActiveCall,
    TurnExecution,
)
from ghrah_core.legacy.agents.entity.managed_effects import ManagedCallAddress
from ghrah_core.legacy.agents.entity.managed_input import InputRequest
from ghrah_core.legacy.agents.entity.managed_tools import LogicalToolCall
from ghrah_core.legacy.agents.entity.termination import TurnCompletion
from ghrah_core.legacy.agents.entity.tool_approval import ApprovedPlan
from ghrah_core.legacy.agents.entity.tool_invocation import ManagedInvocation
from ghrah_core.legacy.agents.entity.turn_state import (
    ToolCall,
    ToolResult,
)
from ghrah_core.legacy.agents.service.action_chain import StepKind
from ghrah_core.legacy.agents.service.errors import TurnStoppedError
from ghrah_core.legacy.agents.service.managed_input import (
    needs_input,
    prepare_input,
)
from ghrah_core.legacy.agents.service.managed_tools import ManagedToolLedger
from ghrah_core.legacy.agents.service.termination import completion_text
from ghrah_core.legacy.agents.service.tool_invocation import (
    authorize_invocation,
    execute_invocation,
    resolve_invocation,
)
from ghrah_core.legacy.agents.service.turn_actions import update_default_tools
from ghrah_core.legacy.agents.service.turn_signal import HardPauseError as _HardPauseError
from ghrah_core.legacy.agents.service.turn_signal import TurnSignal
from ghrah_core.legacy.communication.managed_messages import effect_receipt
from ghrah_core.legacy.communication.records import DeliveryClaim, MessageKind
from ghrah_core.legacy.communication.service import MessageService
from ghrah_core.legacy.errors import CoreError
from ghrah_core.legacy.persistence.database import transaction
from ghrah_core.legacy.validation import identifier


class TurnToolService:
    """执行一轮里模型声明或请求的工具，并维护调用期间对工具侧可见的上下文。"""

    def __init__(self, db: sqlite3.Connection, messages: MessageService, abilities: AbilityAccess):
        self._db = db
        self._ledger = ManagedToolLedger(db)
        self._messages = messages
        self._chains = messages.action_chains
        self._abilities = abilities
        self._current: ContextVar[ActiveCall | None] = ContextVar("ability_call", default=None)

    def active_call(self, run: AgentRun) -> ActiveCall | None:
        """返回属于该运行实例的当前调用快照，不修改或校验领取。"""
        current = self._current.get()
        if current is None or current.claim.run != run:
            return None
        return current

    def plan_tool_batch(
        self,
        execution: TurnExecution,
        calls: tuple[ToolCall, ...],
        tools: tuple[BoundTool, ...],
        seen: set[str],
    ) -> None:
        """校验并规划一批模型请求的工具调用，供续跑按步骤执行。"""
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

    async def resume_tool_batch(
        self, execution: TurnExecution, signal: TurnSignal, previous_text: str
    ) -> str:
        """执行或接续当前迭代的工具批次，把调用与结果写回检查点输入。"""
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

    async def execute_tool(
        self,
        execution: TurnExecution,
        signal: TurnSignal,
        tool: BoundTool,
        answer: ToolCall,
        previous_text: str,
    ) -> JsonValue | TurnCompletion:
        """通过旧通道执行一轮模型请求的单个工具调用。"""
        claim = execution.claim
        self._step(execution, "tool_requested", call_id=answer.call_id, tool_name=answer.name)
        token = self._current.set(ActiveCall(claim, answer.visible_text, previous_text))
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

    async def _run_logical_tool(
        self,
        execution: TurnExecution,
        signal: TurnSignal,
        item: LogicalToolCall,
        previous_text: str,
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
        token = self._current.set(ActiveCall(claim, call.visible_text, previous_text, address))
        try:
            result = await signal.work(
                execute_invocation(
                    invocation,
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
        authorize_invocation(invocation, self._abilities, claim)

    def _begin_managed_tool(self, execution: TurnExecution, item: LogicalToolCall) -> None:
        self._ledger.start(execution.claim, item)
        self._step(execution, "tool_requested", call_id=item.call.call_id, tool_name=item.call.name)

    def _complete_from_tool(
        self,
        execution: TurnExecution,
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
        raise TurnStoppedError(turn)

    async def _prepare_tool_input(
        self,
        execution: TurnExecution,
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
        raise TurnStoppedError(turn)

    def _settle_managed_tool(
        self, execution: TurnExecution, item: LogicalToolCall, value: JsonValue, error: str | None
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
        self, execution: TurnExecution, item: LogicalToolCall, value: JsonValue, error: str | None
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

    def _step(self, execution: TurnExecution, kind: StepKind, **fields: str | None) -> None:
        execution.head = self._chains.step(
            execution.claim, kind, expected_head=execution.head, **fields
        )
