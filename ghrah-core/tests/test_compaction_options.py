from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from ghrah.legacy.agents.entity.model_options import ModelOptions
from ghrah.legacy.agents.entity.turn_contracts import ModelInputBudget
from ghrah.legacy.agents.entity.turn_state import ExecutionCheckpoint
from ghrah.legacy.agents.service.turn_budget import TurnBudget
from ghrah.legacy.agents.service.turn_signal import TurnSignal
from ghrah.legacy.chat.actor import Message, ModelError
from ghrah.legacy.errors import CoreError


def test_summary_capacity_follows_only_the_selected_endpoint():
    settings = {"max_output_tokens": 8000, "context_window_tokens": 32000}
    dialogue = ModelOptions(**settings, temperature=0.5)
    assert dialogue.compaction_target("main") == ("main", ModelOptions(**settings))
    same = ModelOptions(
        **settings, compaction_model_endpoint="main", compaction_max_output_tokens=700
    )
    assert same.compaction_target("main") == (
        "main",
        ModelOptions(context_window_tokens=32000, max_output_tokens=700),
    )
    other = ModelOptions(**settings, compaction_model_endpoint="other")
    assert other.compaction_target("main") == ("other", ModelOptions())


@pytest.mark.parametrize(
    "options",
    [
        {"compaction_max_output_tokens": 0},
        {"compaction_max_output_tokens": True},
        {"compaction_mode": "never"},
        {"compaction_model_endpoint": "  "},
        {"compaction_model_endpoint": "x" * 257},
    ],
)
def test_invalid_compaction_setting_is_rejected(options):
    with pytest.raises(CoreError) as error:
        ModelOptions.validate_wire(options)
    assert error.value.code == "INVALID_ARGUMENT"


@pytest.mark.parametrize(
    ("mode", "tokens", "expected"),
    [
        ("auto", 69, False),
        ("auto", 70, True),
        ("overflow", 90, False),
        ("overflow", 91, True),
        ("manual", 91, False),
    ],
)
async def test_trigger_is_separate_from_the_hard_limit(mode, tokens, expected):
    messages, model, claim = Mock(), Mock(), Mock()
    messages.require_claim.return_value.delivery.pause_mode = None
    claim.configuration.configuration.model_options = ModelOptions(
        compaction_threshold=80, compaction_mode=mode
    )
    model.measure_input.return_value = ModelInputBudget(100, None, tokens, 100, 10)
    model.for_compaction.return_value = object()
    state = ExecutionCheckpoint([Message("user", "当前请求")], uncompressed_history=(0, 0))
    execution = SimpleNamespace(claim=claim, state=state)
    service = TurnBudget(messages, Mock(), Mock())

    async def prepare():
        await service.prepare(execution, model, TurnSignal(), (Mock(),), "call", managed=True)

    if tokens > 90:
        with pytest.raises(ModelError, match="MODEL_CONTEXT_BUDGET_EXCEEDED"):
            await prepare()
    else:
        await prepare()
    assert model.for_compaction.called is expected
