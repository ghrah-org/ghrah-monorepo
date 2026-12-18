"""在同一模型端口核算文本与工具轮次的预算和压缩结果。"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

from ghrah_core.legacy.agents.entity.managed_compaction import HistoryPrefix
from ghrah_core.legacy.agents.entity.turn_contracts import ModelInputBudget
from ghrah_core.legacy.agents.service.branch_context_observations import COMPACTION_WATERMARK
from ghrah_core.legacy.agents.service.managed_compaction import compress_managed_history
from ghrah_core.legacy.chat.actor import Message, ModelError
from ghrah_core.legacy.errors import CoreError

if TYPE_CHECKING:
    from ghrah_core.legacy.ability.records import BoundTool
    from ghrah_core.legacy.agents.entity.execution import TurnExecution
    from ghrah_core.legacy.agents.entity.turn_state import ModelInput
    from ghrah_core.legacy.agents.service.branch_compaction import BranchCompactions
    from ghrah_core.legacy.agents.service.model_usage import ModelUsage
    from ghrah_core.legacy.agents.service.ports import ToolModel
    from ghrah_core.legacy.agents.service.turn_signal import TurnSignal
    from ghrah_core.legacy.communication.service import MessageService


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
        reminder: Message | None = None,
    ) -> None:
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
        threshold = claim.configuration.configuration.model_options.compaction_threshold
        if callable(factory) and budget.near_limit(threshold or COMPACTION_WATERMARK):
            texts = tuple(item for item in state.inputs if isinstance(item, Message))
            structured = bool(tools) or len(texts) != len(state.inputs)
            if structured and managed and state.uncompressed_history is not None:
                budget = await self._compact_managed(execution, signal, factory, measure, budget)
            elif (
                not structured
                and state.iterations == 0
                and claim.checkpoint is None
                and all(block.type == "text" for item in texts for block in item.blocks)
            ):
                budget = await self._compact_text(
                    execution, signal, factory, texts, measure, budget
                )
        if self._messages.require_claim(claim).delivery.pause_mode:
            return
        if not budget.fits_ipc:
            raise ModelError("MODEL_INPUT_TOO_LARGE")
        if budget.fits_model_context is False:
            raise ModelError("MODEL_CONTEXT_BUDGET_EXCEEDED")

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
            preview = None
            previous = budget
            while True:
                candidate = await signal.work(
                    self._compactions.preview_for_turn(
                        claim,
                        execution.head,
                        factory(claim.configuration.configuration.model_endpoint),
                        inputs,
                        state.endpoint_revision,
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
        inputs = state.inputs
        previous = budget
        try:
            while True:
                result = await signal.work(
                    compress_managed_history(
                        claim,
                        prefix,
                        inputs,
                        factory(claim.configuration.configuration.model_endpoint),
                        state.endpoint_revision,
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
                    state.uncompressed_history = None
                    return budget
                candidate, prefix = result
                revised = measure(candidate)
                if revised.encoded_bytes >= previous.encoded_bytes:
                    observations.record_automatic(claim, "unchanged", "SUMMARY_NOT_SHORTER")
                    state.uncompressed_history = None
                    return budget
                if revised.fits_ipc and revised.fits_model_context is not False:
                    break
                previous, inputs = revised, list(candidate)
        except (CoreError, ModelError) as exc:
            self._messages.require_claim(claim)
            state.uncompressed_history = None
            observations.record_automatic(claim, "failed", exc.code)
            return budget
        state.inputs = list(candidate)
        state.uncompressed_history = (
            (prefix.start, prefix.end) if prefix.summarizable(state.inputs) is not None else None
        )
        observations.record_budget(claim, revised)
        observations.record_automatic(claim, "compacted")
        return revised
