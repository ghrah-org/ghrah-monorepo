import pytest
from ghrah.agents.model_usage import TokenUsage
from ghrah_subject.agent_runtime.model_receipts import read_usage


@pytest.mark.parametrize(
    ("api_format", "usage", "expected"),
    [
        (
            "openai.chat_completions",
            {
                "prompt_tokens": 100,
                "completion_tokens": 20,
                "prompt_tokens_details": {"cached_tokens": 70, "cache_write_tokens": 0},
            },
            TokenUsage(100, 20, 70, 0),
        ),
        (
            "openai.responses",
            {
                "input_tokens": 42,
                "output_tokens": 5,
                "input_tokens_details": {"cached_tokens": 8, "cache_write_tokens": 25},
            },
            TokenUsage(42, 5, 8, 25),
        ),
        (
            "anthropic.messages",
            {
                "input_tokens": 20,
                "output_tokens": 10,
                "cache_read_input_tokens": 60,
                "cache_creation_input_tokens": 30,
            },
            TokenUsage(110, 10, 60, 30),
        ),
        ("anthropic.messages", {"input_tokens": 0, "output_tokens": 0}, TokenUsage(0, 0)),
        ("openai.responses", {"input_tokens": False, "output_tokens": 8}, None),
        ("openai.chat_completions", None, None),
    ],
)
def test_token_usage_is_normalized(api_format, usage, expected):
    assert read_usage(api_format, usage) == expected
