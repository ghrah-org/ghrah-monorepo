import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from ghrah.legacy.agents.entity.model_options import ModelOptions
from ghrah.legacy.agents.entity.turn_state import ExecutionCheckpoint, ToolCall, ToolResult
from ghrah.legacy.agents.service.managed_compaction import summarizable
from ghrah.legacy.agents.service.model_tool_wire import input_wire
from ghrah.legacy.agents.service.turn_budget import TurnBudget
from ghrah.legacy.agents.service.turn_signal import TurnSignal
from ghrah.legacy.chat.actor import Message, ModelError
from ghrah.project_runtime.endpoint_token_budget import EndpointTokenLimits


async def test_remaining_history_can_be_compacted_again_after_a_large_tool_result():
    limits = EndpointTokenLimits(8192, 1024)
    batches = []

    class Model:
        def for_compaction(self, endpoint):
            return self

        def measure_input(self, inputs, tools, call_id):
            return limits.measure({"messages": [input_wire(item) for item in inputs]}, None)

        async def step(self, inputs, tools):
            batch = json.loads(inputs[-1].text)["turns"]
            batches.append([item["input"] for item in batch])
            return "保留决策"

    messages = Mock()
    messages.require_claim.return_value.delivery.pause_mode = None
    service = TurnBudget(messages, Mock(), Mock())
    claim = Mock()
    claim.configuration.configuration.model_options = ModelOptions(compaction_threshold=85)
    history = [
        message
        for n in range(28)
        for message in (Message("user", str(n)), Message("assistant", "x" * 400))
    ]
    current = Message("user", "查询")
    state = ExecutionCheckpoint([*history, current], uncompressed_history=(0, len(history)))
    execution = SimpleNamespace(claim=claim, state=state)
    model = Model()
    await service.prepare(execution, model, TurnSignal(), (Mock(),), "first", managed=True)
    assert batches == [[str(n) for n in range(8)], [str(n) for n in range(8, 16)]]
    call = ToolCall("lookup", "lookup", {}, "")
    result = ToolResult("lookup", "y" * 3800)
    state.inputs.extend([call, result])
    frozen = state.encode()
    with pytest.raises(ModelError, match="MODEL_CONTEXT_BUDGET_EXCEEDED"):
        await service.prepare(
            execution, model, TurnSignal(), (Mock(),), "retry", managed=True, frozen=True
        )
    assert state.encode() == frozen and len(batches) == 2
    await service.prepare(execution, model, TurnSignal(), (Mock(),), "next", managed=True)
    assert batches[-1] == [str(n) for n in range(16, 24)]
    assert len(batches) == 3
    assert [item[:2] for item in state.replacements] == [(0, 16), (1, 17), (2, 18)]
    assert ExecutionCheckpoint.decode(state.encode()).replacements == state.replacements
    assert state.inputs == [
        *([Message("user", "此前对话摘要：\n保留决策")] * 3),
        *history[-8:],
        current,
        call,
        result,
    ]
    assert model.measure_input(state.inputs, (), "next").fits_model_context


def test_history_selection_keeps_supplements_with_their_trigger():
    from ghrah.legacy.agents.entity.managed_compaction import HistoryPrefix

    inputs = [
        Message("user", "已有摘要"),
        Message("user", "原始输入"),
        Message("user", "补充"),
        Message("assistant", "共同回复"),
    ]
    for index in range(4):
        inputs.extend([Message("user", str(index)), Message("assistant", "近期")])
    assert summarizable(HistoryPrefix(1, len(inputs)), inputs) == [
        (4, "原始输入\n补充", "共同回复")
    ]


async def test_auto_summary_includes_old_tool_pairs_and_keeps_recent_tools_out_of_active_turn():
    limits = EndpointTokenLimits(9000, 512)
    summaries = []

    class Model:
        def for_compaction(self, endpoint):
            return self

        def measure_input(self, inputs, tools, call_id):
            return limits.measure({"messages": [input_wire(item) for item in inputs]}, None)

        async def step(self, inputs, tools):
            summaries.extend(json.loads(inputs[-1].text)["turns"])
            return "保留工具结论"

    def turn(key, size):
        return [
            Message("user", key),
            ToolCall(key, "lookup", {"arg": key}, "查找"),
            ToolResult(key, {"output": "a" * size}),
            Message("user", "补充"),
            Message("assistant", "完成"),
        ]

    old = turn("old", 6000)
    recent = [item for i in range(4) for item in turn(str(i), 200)]
    current = Message("user", "本轮")
    state = ExecutionCheckpoint(
        [*old, *recent, current], uncompressed_history=(0, len(old + recent))
    )
    messages = Mock()
    messages.require_claim.return_value.delivery.pause_mode = None
    claim = Mock()
    claim.configuration.configuration.model_options = ModelOptions()
    service = TurnBudget(messages, Mock(), Mock())
    execution = SimpleNamespace(claim=claim, state=state)
    model = Model()
    assert not model.measure_input(state.inputs, (), "before").fits_model_context
    await service.prepare(execution, model, TurnSignal(), (), "new", managed=True)
    assert len(summaries) == 1
    prompt = summaries[0]["input"].splitlines()
    assert prompt[0] == "old" and prompt[-1] == "补充"
    assert [json.loads(s) for s in prompt[1:3]] == [input_wire(item) for item in old[1:3]]
    restored = ExecutionCheckpoint.decode(state.encode())
    assert restored.inputs[1:] == [*recent, current]
    assert restored.active_inputs == [current]
    assert model.measure_input(restored.inputs, (), "after").fits_model_context
