"""在同一模型端口核算文本与工具轮次的预算和压缩结果。"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

from ghrah.legacy.agents.entity.managed_compaction import HistoryPrefix
from ghrah.legacy.agents.entity.model_options import ModelOptions
from ghrah.legacy.agents.entity.turn_contracts import ModelInputBudget
from ghrah.legacy.agents.service.branch_context_observations import COMPACTION_WATERMARK
from ghrah.legacy.agents.service.managed_compaction import compress_managed_history, summarizable
from ghrah.legacy.chat.actor import Message, ModelError
from ghrah.legacy.errors import CoreError

if TYPE_CHECKING:
    from ghrah.legacy.ability.records import BoundTool
    from ghrah.legacy.agents.entity.execution import TurnExecution
    from ghrah.legacy.agents.entity.turn_state import ModelInput
    from ghrah.legacy.agents.service.branch_compaction import BranchCompactions
    from ghrah.legacy.agents.service.model_usage import ModelUsage
    from ghrah.legacy.agents.service.ports import ToolModel
    from ghrah.legacy.agents.service.turn_signal import TurnSignal
    from ghrah.legacy.communication.service import MessageService


def fold_budget(budget: ModelInputBudget, options: ModelOptions) -> int | None:
    """沿用端点的 UTF-8 保守估算和实际输出预留，取最早触发的输入水位。"""
    percent = (
        (options.compaction_threshold or COMPACTION_WATERMARK)
        if options.compaction_mode in (None, "auto")
        else 100
    )
    limits = []
    if budget.context_window_tokens is not None:
        limits.append(budget.context_window_tokens * percent // 100 - budget.reserved_output_tokens)
    if budget.ipc_limit_bytes is not None:
        limits.append(budget.ipc_limit_bytes * percent // 100)
    if not limits:
        return None
    return max(1, min(limits) * (options.payload_fold_percent or 10) // 100)


class TurnBudget:
    """读写领取所属分支的预算、自动压缩状态和摘要。"""

    def __init__(
        self, messages: MessageService, compactions: BranchCompactions, usage: ModelUsage
    ) -> None:
        self._messages, self._compactions, self._usage = messages, compactions, usage

    async def prepare(
        self,
        execution: TurnExecution,
        model: ToolModel,
        signal: TurnSignal,
        tools: tuple[BoundTool, ...],
        call_id: str,
        *,
        managed: bool,
        frozen: bool = False,
        changing: bool = False,
        reminder: Message | None = None,
    ) -> int | None:
        """预检即将提交的真实输入，在适用时尝试压缩已完成的旧历史。"""
        claim, state = execution.claim, execution.state
        measure_input = getattr(model, "measure_input", None)
        if not callable(measure_input):
            return
        addition = (reminder,) if reminder is not None else ()

        def measure(inputs: tuple[ModelInput, ...]) -> ModelInputBudget:
            return measure_input((*inputs, *addition), tools, call_id)

        budget = measure(tuple(state.inputs))
        self._messages.require_claim(claim)
        observations = self._compactions.observations
        observations.record_budget(claim, budget)
        factory = getattr(model, "for_compaction", None)
        options = claim.configuration.configuration.model_options
        if options.compaction_mode == "overflow":
            triggered = not budget.fits_ipc or budget.fits_model_context is False
        else:
            triggered = options.compaction_mode != "manual" and budget.near_limit(
                options.compaction_threshold or COMPACTION_WATERMARK
            )
        if not frozen and callable(factory) and triggered:
            texts = tuple(item for item in state.inputs if isinstance(item, Message))
            structured = bool(tools) or len(texts) != len(state.inputs)
            if (structured or changing) and managed and state.uncompressed_history is not None:
                start, end = state.uncompressed_history
                if start < end or state.iterations == 0:
                    budget = await self._compact_managed(
                        execution, signal, factory, measure, budget
                    )
            elif (
                not structured
                and not changing
                and state.iterations == 0
                and claim.checkpoint is None
                and all(block.type == "text" for item in texts for block in item.blocks)
            ):
                budget = await self._compact_text(
                    execution, signal, factory, texts, measure, budget
                )
        if self._messages.require_claim(claim).delivery.pause_mode:
            return
        self.check(budget)
        return fold_budget(budget, options)

    @staticmethod
    def check(budget: ModelInputBudget) -> None:
        """最终地址确定后仍须满足传输上限和端点窗口。"""
        if not budget.fits_ipc:
            raise ModelError("MODEL_INPUT_TOO_LARGE")
        if budget.fits_model_context is False:
            raise ModelError("MODEL_CONTEXT_BUDGET_EXCEEDED")

    @staticmethod
    async def _summary_model(
        execution: TurnExecution, signal: TurnSignal, factory: Callable[[str | None], ToolModel]
    ) -> tuple[ToolModel, str | None]:
        config = execution.claim.configuration.configuration
        model = factory(config.model_endpoint)
        prepare = getattr(model, "prepare", None)
        if not callable(prepare):
            return model, None
        # 同一轮的多批摘要共用一次端点探测。独立端点不能借用对话修订。
        endpoint = config.model_options.compaction_model_endpoint
        expected = (
            execution.state.endpoint_revision if endpoint in (None, config.model_endpoint) else None
        )
        return model, await signal.work(prepare(expected))

    async def _compact_text(
        self,
        execution: TurnExecution,
        signal: TurnSignal,
        factory: Callable[[str | None], ToolModel],
        inputs: tuple[Message, ...],
        measure: Callable[[tuple[ModelInput, ...]], ModelInputBudget],
        budget: ModelInputBudget,
    ) -> ModelInputBudget:
        claim, state = execution.claim, execution.state
        observations = self._compactions.observations
        observations.record_automatic(claim, "running")
        try:
            model, revision = await self._summary_model(execution, signal, factory)
            preview = None
            previous = budget
            while True:
                candidate = await signal.work(
                    self._compactions.preview_for_turn(
                        claim,
                        execution.head,
                        model,
                        inputs,
                        revision,
                        preview,
                    )
                )
                if self._messages.require_claim(claim).delivery.pause_mode:
                    return budget
                if candidate is None:
                    reason = "SUMMARY_OVER_BUDGET" if preview else "NO_COMPRESSIBLE_HISTORY"
                    observations.record_automatic(claim, "unchanged", reason)
                    return budget
                preview = candidate
                inputs = preview.inputs
                revised = measure(inputs)
                if revised.encoded_bytes >= previous.encoded_bytes:
                    observations.record_automatic(claim, "unchanged", "SUMMARY_NOT_SHORTER")
                    return budget
                if revised.fits_ipc and revised.fits_model_context is not False:
                    break
                previous = revised
            head = self._compactions.adopt_for_turn(claim, preview, revised)
        except (CoreError, ModelError) as exc:
            if self._messages.require_claim(claim).delivery.pause_mode is None:
                observations.record_automatic(claim, "failed", exc.code)
            return budget
        if head is None:
            return budget
        execution.head = head
        state.inputs = list(preview.inputs)
        state.uncompressed_history = None
        return revised

    async def _compact_managed(
        self,
        execution: TurnExecution,
        signal: TurnSignal,
        factory: Callable[[str | None], ToolModel],
        measure: Callable[[tuple[ModelInput, ...]], ModelInputBudget],
        budget: ModelInputBudget,
    ) -> ModelInputBudget:
        claim, state = execution.claim, execution.state
        assert state.uncompressed_history is not None
        observations = self._compactions.observations
        observations.record_automatic(claim, "running")
        prefix = HistoryPrefix(*state.uncompressed_history)
        # 压缩停止后仍保留本轮起点，避免把旧工具当成本轮已执行的调用。
        exhausted = (prefix.end, prefix.end)
        inputs = state.inputs
        previous = budget
        replacements = []
        try:
            model, _ = await self._summary_model(execution, signal, factory)
            while True:
                result = await signal.work(
                    compress_managed_history(
                        claim,
                        prefix,
                        inputs,
                        model,
                        self._usage,
                    )
                )
                if self._messages.require_claim(claim).delivery.pause_mode:
                    return budget
                if result is None:
                    reason = (
                        "NO_COMPRESSIBLE_HISTORY"
                        if inputs is state.inputs
                        else "SUMMARY_OVER_BUDGET"
                    )
                    observations.record_automatic(claim, "unchanged", reason)
                    state.uncompressed_history = exhausted
                    return budget
                candidate, prefix, replacement = result
                replacements.append(replacement)
                revised = measure(candidate)
                if revised.encoded_bytes >= previous.encoded_bytes:
                    observations.record_automatic(claim, "unchanged", "SUMMARY_NOT_SHORTER")
                    state.uncompressed_history = exhausted
                    return budget
                if revised.fits_ipc and revised.fits_model_context is not False:
                    break
                previous, inputs = revised, list(candidate)
        except (CoreError, ModelError) as exc:
            self._messages.require_claim(claim)
            state.uncompressed_history = exhausted
            observations.record_automatic(claim, "failed", exc.code)
            return budget
        state.inputs = list(candidate)
        state.replacements += tuple(replacements)
        state.uncompressed_history = (
            (prefix.start, prefix.end)
            if summarizable(prefix, state.inputs)
            else (prefix.end, prefix.end)
        )
        observations.record_budget(claim, revised)
        observations.record_automatic(claim, "compacted")
        return revised
