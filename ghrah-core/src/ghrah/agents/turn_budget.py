"""在同一模型端口核算文本与工具轮次的预算和压缩结果。"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

from ghrah.agents.branch_context_observations import COMPACTION_WATERMARK
from ghrah.agents.managed_compaction import HistoryPrefix, compress_managed_history
from ghrah.agents.turn_contracts import ModelInputBudget
from ghrah.chat.actor import Message, ModelError
from ghrah.errors import CoreError

if TYPE_CHECKING:
    from ghrah.ability.records import BoundTool
    from ghrah.agents.branch_compaction import BranchCompactions
    from ghrah.agents.model_usage import ModelUsage
    from ghrah.agents.turn_executor import ToolModel, TurnSignal, _Execution
    from ghrah.agents.turn_state import ModelInput
    from ghrah.communication.service import MessageService


class TurnBudget:
    """读写领取所属分支的预算、自动压缩状态和摘要。"""

    def __init__(
        self, messages: MessageService, compactions: BranchCompactions, usage: ModelUsage
    ) -> None:
        self._messages, self._compactions, self._usage = messages, compactions, usage

    async def prepare(
        self,
        execution: _Execution,
        model: ToolModel,
        signal: TurnSignal,
        tools: tuple[BoundTool, ...],
        call_id: str,
        *,
        managed: bool,
    ) -> None:
        """预检即将提交的真实输入，在适用时尝试压缩已完成的旧历史。"""
        claim, state = execution.claim, execution.state
        measure_input = getattr(model, "measure_input", None)
        if not callable(measure_input):
            return

        def measure(inputs: tuple[ModelInput, ...]) -> ModelInputBudget:
            return measure_input(inputs, tools, call_id)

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
        execution: _Execution,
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
            preview = await signal.work(
                self._compactions.preview_for_turn(
                    claim,
                    execution.head,
                    factory(claim.configuration.configuration.model_endpoint),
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
            if reason := _rejection(budget, revised):
                observations.record_automatic(claim, "unchanged", reason)
                return budget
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
        execution: _Execution,
        signal: TurnSignal,
        factory: Callable[[str | None], ToolModel],
        measure: Callable[[tuple[ModelInput, ...]], ModelInputBudget],
        budget: ModelInputBudget,
    ) -> ModelInputBudget:
        claim, state = execution.claim, execution.state
        assert state.uncompressed_history is not None
        observations = self._compactions.observations
        observations.record_automatic(claim, "running")
        try:
            candidate = await signal.work(
                compress_managed_history(
                    claim,
                    HistoryPrefix(*state.uncompressed_history),
                    state.inputs,
                    factory(claim.configuration.configuration.model_endpoint),
                    state.endpoint_revision,
                    self._usage,
                )
            )
        except (CoreError, ModelError) as exc:
            self._messages.require_claim(claim)
            state.uncompressed_history = None
            observations.record_automatic(claim, "failed", exc.code)
            return budget
        self._messages.require_claim(claim)
        state.uncompressed_history = None
        if candidate is None:
            observations.record_automatic(claim, "unchanged", "NO_COMPRESSIBLE_HISTORY")
            return budget
        revised = measure(candidate)
        if reason := _rejection(budget, revised):
            observations.record_automatic(claim, "unchanged", reason)
            return budget
        state.inputs = list(candidate)
        observations.record_budget(claim, revised)
        observations.record_automatic(claim, "compacted")
        return revised


def _rejection(before: ModelInputBudget, after: ModelInputBudget) -> str | None:
    if not after.fits_ipc or after.fits_model_context is False:
        return "SUMMARY_OVER_BUDGET"
    if after.encoded_bytes >= before.encoded_bytes:
        return "SUMMARY_NOT_SHORTER"
    return None
