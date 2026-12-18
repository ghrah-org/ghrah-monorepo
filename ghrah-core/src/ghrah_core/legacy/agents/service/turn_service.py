"""回合执行服务：领取一个轮次，驱动模型与工具循环，并原子地暂停或结算。"""

import asyncio
import sqlite3
import traceback
from dataclasses import replace
from uuid import uuid4

from ghrah_core.legacy.ability.access import AbilityAccess
from ghrah_core.legacy.ability.records import BoundTool, ToolRef
from ghrah_core.legacy.agents.entity.directory import AgentRun
from ghrah_core.legacy.agents.entity.execution import TurnExecution
from ghrah_core.legacy.agents.entity.managed_effects import ManagedCallAddress
from ghrah_core.legacy.agents.entity.managed_input import HumanInputPort
from ghrah_core.legacy.agents.entity.model_usage import MeteredReply
from ghrah_core.legacy.agents.entity.termination import TurnCompletion
from ghrah_core.legacy.agents.entity.turn_contracts import TurnToolPolicy
from ghrah_core.legacy.agents.entity.turn_state import (
    ExecutionCheckpoint,
    ModelInput,
    ToolCall,
    ToolResult,
)
from ghrah_core.legacy.agents.service.action_chain import StepKind
from ghrah_core.legacy.agents.service.branch_compaction import BranchCompactions
from ghrah_core.legacy.agents.service.branch_tools import resolve_branch_tools
from ghrah_core.legacy.agents.service.errors import TurnStoppedError
from ghrah_core.legacy.agents.service.model_usage import ModelUsage
from ghrah_core.legacy.agents.service.ports import ToolModel
from ghrah_core.legacy.agents.service.skill_catalog import bound_skills_message
from ghrah_core.legacy.agents.service.tool_service import TurnToolService
from ghrah_core.legacy.agents.service.turn_budget import TurnBudget
from ghrah_core.legacy.agents.service.turn_signal import HardPauseError as _HardPauseError
from ghrah_core.legacy.agents.service.turn_signal import TurnSignal
from ghrah_core.legacy.chat.actor import Message, ModelError
from ghrah_core.legacy.communication.records import DeliveryClaim, MessageKind, TurnRecord
from ghrah_core.legacy.communication.service import MessageService
from ghrah_core.legacy.errors import CoreError
from ghrah_core.legacy.validation import identifier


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
        self._messages = messages
        self._chains = messages.action_chains
        self._abilities = abilities
        self._usage = usage
        self._budget = TurnBudget(messages, compactions, usage)
        self._tools = TurnToolService(db, messages, abilities)

    def active_branch(self, run: AgentRun) -> str | None:
        """返回当前调用任务的轮次分支。"""
        current = self._tools.active_call(run)
        if current is None:
            return None
        return self._messages.require_claim(current.claim).delivery.branch_id

    def active_reply(self, run: AgentRun) -> tuple[str, str] | None:
        """读取当前工具调用的可见文本及本轮前一次可见回复。"""
        current = self._tools.active_call(run)
        if current is None:
            return None
        self._messages.require_claim(current.claim)
        return current.visible_text, current.previous_text

    def active_managed_call(self, run: AgentRun) -> ManagedCallAddress | None:
        """读取当前受管工具的可信地址并重新核对领取。"""
        current = self._tools.active_call(run)
        if current is None:
            return None
        self._messages.require_claim(current.claim)
        return current.address

    def active_tool_policy(self, run: AgentRun, entry: ToolRef) -> TurnToolPolicy | None:
        """只向持有该系统入口的有效受管调用提供领取范围。"""
        current = self._tools.active_call(run)
        if current is None or current.address is None:
            return None
        self._messages.require_claim(current.claim)
        policy = current.claim.tool_policy
        if policy and any(
            tool.ref == entry and tool.binding_id == current.address.binding_id
            for tool in policy.managed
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
        execution = TurnExecution(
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
        except TurnStoppedError as stopped:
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

    def _refresh_tool_policy(self, execution: TurnExecution, model: ToolModel) -> None:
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

    async def _generate(
        self, execution: TurnExecution, model: ToolModel, signal: TurnSignal
    ) -> None:
        """反复调用模型并执行工具，直到 ``execution.state.reply`` 有了最终文本。

        参数：
            execution: 本轮唯一可变现场，形状见 ``TurnExecution``。
                - ``claim``：``DeliveryClaim`` 冻结快照，包含 ``run``（AgentRun）、
                  ``turn``（TurnRecord：消息与投递）、``configuration``（分支配置、
                  系统提示词、模型端点）、``checkpoint``（恢复串）与 ``tool_policy``
                  （本轮工具声明与目标范围）。这里只替换 ``claim``，不改原对象。
                - ``state``：``ExecutionCheckpoint``。``inputs`` 是
                  ``Message | ToolCall | ToolResult`` 的列表，初始为系统提示词、
                  历史消息和本轮用户消息；每次请求只在本次 ``requested`` 末尾追加
                  Skill 提醒（不写回 ``inputs``），每次工具调用追加一对
                  ``ToolCall``/``ToolResult``，最后写入最终 ``reply``。
                - ``head``：动作链当前头节点 ID，每次记录模型回复或工具步骤后推进。
                - ``human_input``：人类输入探测回调；不需要 None。

            model: 宿主模型端口，通常为 ``ProjectTextModel``。执行器读取
                ``managed_tool_calls`` 选择受管或兼容通道，读取 ``supports_tool_calls``
                决定能否声明工具；真正请求经 ``_model_step`` 调
                ``step_for_turn(inputs, tools, call_id)`` 或 ``step(inputs, tools)``。
                ``tools`` 是 ``BoundTool`` 元组，发给模型前由 ``tool_definition``
                压成 ``{name, description, parameters}``。

            signal: 本轮的 ``TurnSignal``。外部模型调用通过 ``signal.work(...)``
                提交；硬暂停时只取消该在途调用，执行器继续向上抛出
                ``_HardPauseError``，由 ``execute`` 保存检查点。

        返回与异常：
            正常返回时最终回复已写入 ``state.reply``，由 ``execute`` 负责结算；
            ``CoreError``/``ModelError`` 等在那里结算为暂停或失败，``STALE_*``
            与取消则继续向上抛出。
        """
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
            previous_text = await self._tools.resume_tool_batch(execution, signal, previous_text)
        seen = {item.call_id for item in state.inputs if isinstance(item, ToolCall)}
        budget = claim.configuration.configuration.max_iterations
        while state.reply is None and not self._messages.require_claim(claim).delivery.pause_mode:
            if budget >= 0 and state.iterations >= budget:
                raise CoreError("TURN_BUDGET_EXHAUSTED", "轮次已用尽迭代预算")
            self._refresh_tool_policy(execution, model)
            policy = execution.claim.tool_policy
            # 每次请求前从实例绑定重建声明：受管通道取 managed，旧通道取 legacy。
            tools = (policy.managed if managed else policy.legacy) if policy is not None else ()
            call_id = uuid4().hex
            # Skill 不占 tools 槽位，而是作为额外的 user 消息追加在本轮 inputs 末尾。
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
                    self._tools.plan_tool_batch(execution, receipt.tool_calls, tools, seen)
                    previous_text = await self._tools.resume_tool_batch(
                        execution, signal, previous_text
                    )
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
            result = await self._tools.execute_tool(execution, signal, tool, answer, previous_text)
            if isinstance(result, TurnCompletion):
                state.reply = result.text
                return
            if answer.visible_text.strip():
                previous_text = answer.visible_text
            seen.add(answer.call_id)
            state.inputs.extend((answer, ToolResult(answer.call_id, result)))

    def _step(self, execution: TurnExecution, kind: StepKind, **fields: str | None) -> None:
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
