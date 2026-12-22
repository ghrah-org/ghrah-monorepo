"""固定工具调用身份，在同一领取和账本内执行、恢复并采用工具结果。"""

import sqlite3
from contextvars import ContextVar

from ghrah.legacy.ability.access import AbilityAccess
from ghrah.legacy.ability.records import BoundTool, JsonValue, ToolOutcome, ToolRef
from ghrah.legacy.ability.system_entries import CONFIGURATION_ACTIONS, END_TASK
from ghrah.legacy.agents.entity.action_chain import StepKind
from ghrah.legacy.agents.entity.directory import AgentRun
from ghrah.legacy.agents.entity.execution import ActiveCall, TurnExecution
from ghrah.legacy.agents.entity.managed_effects import ManagedCallAddress
from ghrah.legacy.agents.entity.managed_input import InputRequest
from ghrah.legacy.agents.entity.managed_tools import LogicalToolCall
from ghrah.legacy.agents.entity.termination import TurnCompletion
from ghrah.legacy.agents.entity.tool_approval import ApprovedPlan, DirectPlan, ExecutionPlan
from ghrah.legacy.agents.entity.tool_invocation import ManagedInvocation
from ghrah.legacy.agents.entity.turn_contracts import TurnToolPolicy
from ghrah.legacy.agents.entity.turn_state import ToolCall, ToolResult
from ghrah.legacy.agents.service.errors import TurnStoppedError
from ghrah.legacy.agents.service.managed_input import needs_input, prepare_input
from ghrah.legacy.agents.service.managed_tools import ManagedToolLedger
from ghrah.legacy.agents.service.termination import completion_text
from ghrah.legacy.agents.service.tool_invocation import (
    authorize_invocation,
    execute_invocation,
    resolve_invocation,
)
from ghrah.legacy.agents.service.tool_projection import model_pair
from ghrah.legacy.agents.service.turn_actions import update_default_tools
from ghrah.legacy.agents.service.turn_completion import CompletionCall, TurnCompletions
from ghrah.legacy.agents.service.turn_log import turn_log
from ghrah.legacy.agents.service.turn_signal import HardPauseError as _HardPauseError
from ghrah.legacy.agents.service.turn_signal import TurnSignal
from ghrah.legacy.communication.managed_messages import effect_receipt
from ghrah.legacy.communication.records import DeliveryClaim, MessageKind
from ghrah.legacy.communication.service import MessageService
from ghrah.legacy.errors import CoreError
from ghrah.legacy.persistence.database import transaction


class TurnToolService:
    """管理当前工具调用、授权校验和持久化回执。"""

    def __init__(
        self, db: sqlite3.Connection, messages: MessageService, abilities: AbilityAccess
    ) -> None:
        self._db = db
        self.ledger = ManagedToolLedger(db)
        self.completions = TurnCompletions(abilities, messages)
        self._messages = messages
        self._chains = messages.action_chains
        self._abilities = abilities
        self._current: ContextVar[ActiveCall | None] = ContextVar("ability_call", default=None)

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

    async def legacy_result(
        self,
        execution: TurnExecution,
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

    async def resume_tool_batch(
        self, execution: TurnExecution, signal: TurnSignal, previous_text: str
    ) -> str:
        claim, state = execution.claim, execution.state
        batch = self.ledger.batch(claim, state.iterations)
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
        turn_log.tool_batch_completed(claim.turn.turn_id, state.iterations)
        return previous_text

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
        if ready is not None:
            turn_log.tool_returned(call.call_id, call.name, turn_id=claim.turn.turn_id, error=error)
            return ready
        assert invocation is not None
        address = ManagedCallAddress.claimed(
            claim, item.step, item.position, invocation.declaration.binding_id
        )

        async def dispatch() -> tuple[ToolOutcome, CompletionCall | None]:
            with self.completions.track(address, claim, invocation) as completion:
                turn_log.tool_called(call.call_id, call.name, turn_id=claim.turn.turn_id)
                result = await execute_invocation(
                    invocation,
                    self._abilities,
                    claim,
                    address,
                    approval,
                    call.call_id,
                    lambda: self._authorize(claim, invocation),
                )
                return result, completion

        token = self._current.set(ActiveCall(claim, call.visible_text, previous_text, address))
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
        authorize_invocation(invocation, self._abilities, claim)

    def _begin_managed_tool(self, execution: TurnExecution, item: LogicalToolCall) -> None:
        self.ledger.start(execution.claim, item)
        execution.state.waiting_id = None
        self._step(execution, "tool_requested", call_id=item.call.call_id, tool_name=item.call.name)

    def _complete_from_tool(
        self,
        execution: TurnExecution,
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
            self.ledger.finish(claim, item, result, None, ends_turn=True)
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
        turn_log.tool_ended_turn(item.call.call_id, item.call.name, turn_id=claim.turn.turn_id)
        raise TurnStoppedError(turn)

    async def _prepare_tool_input(
        self,
        execution: TurnExecution,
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
        raise TurnStoppedError(turn)

    def _settle_managed_tool(
        self, execution: TurnExecution, item: LogicalToolCall, value: JsonValue, error: str | None
    ) -> JsonValue:
        if item.state == "running":
            value = self.ledger.interrupt(execution.claim, item)
            error = (
                "TOOL_INTERRUPTED"
                if isinstance(value, dict) and value.get("effect") == "unknown"
                else None
            )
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
                self.ledger.finish(execution.claim, item, value, error)
        turn_log.tool_returned(
            item.call.call_id, item.call.name, turn_id=execution.claim.turn.turn_id, error=error
        )
        self._adopt_tool(execution, item)
        return value

    def _record_tool_result(
        self, execution: TurnExecution, item: LogicalToolCall, value: JsonValue, error: str | None
    ) -> None:
        self.ledger.finish(execution.claim, item, value, error)
        self._adopt_tool(execution, item)

    def _adopt_tool(self, execution: TurnExecution, item: LogicalToolCall) -> None:
        if self._messages.require_claim(execution.claim).delivery.pause_mode:
            raise _HardPauseError
        execution.head = self.ledger.adopt(self._chains, execution.claim, item, execution.head)

    async def _tool(
        self,
        execution: TurnExecution,
        signal: TurnSignal,
        tool: BoundTool,
        answer: ToolCall,
        previous_text: str,
    ) -> JsonValue | TurnCompletion:
        claim = execution.claim
        (item,) = self.ledger.batch(claim, execution.state.iterations)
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

        async def dispatch() -> JsonValue | TurnCompletion:
            turn_log.tool_called(answer.call_id, answer.name, turn_id=claim.turn.turn_id)
            return await self._abilities.execute(claim.run, tool, answer.arguments)

        token = self._current.set(ActiveCall(claim, answer.visible_text, previous_text))
        try:
            result = await signal.work(dispatch())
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
            self.ledger.finish(claim, item, {"response": result.text}, None, ends_turn=True)
            turn_log.tool_ended_turn(answer.call_id, answer.name, turn_id=claim.turn.turn_id)
            self._adopt_tool(execution, item)
        else:
            self._settle_managed_tool(execution, item, result, None)
        return result

    def _step(self, execution: TurnExecution, kind: StepKind, **fields: str | None) -> None:
        execution.head = self._chains.step(
            execution.claim, kind, expected_head=execution.head, **fields
        )
