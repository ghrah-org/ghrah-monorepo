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
        frozen: bool = False,
        changing: bool = False,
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
        if (
            not frozen
            and callable(factory)
            and budget.near_limit(threshold or COMPACTION_WATERMARK)
        ):
            texts = tuple(item for item in state.inputs if isinstance(item, Message))
            structured = bool(tools) or len(texts) != len(state.inputs)
            if (structured or changing) and managed and state.uncompressed_history is not None:
                budget = await self._compact_managed(execution, signal, factory, measure, budget)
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

    @staticmethod
    def check(budget: ModelInputBudget) -> None:
        """最终地址确定后仍须满足传输上限和端点窗口。"""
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
        prefix = HistoryPrefix(*state.uncompressed_history)
        inputs = state.inputs
        previous = budget
        replacements = []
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
                candidate, prefix, replacement = result
                replacements.append(replacement)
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
        state.replacements += tuple(replacements)
        state.uncompressed_history = (
            (prefix.start, prefix.end) if prefix.summarizable(state.inputs) is not None else None
        )
        observations.record_budget(claim, revised)
        observations.record_automatic(claim, "compacted")
        return revised
