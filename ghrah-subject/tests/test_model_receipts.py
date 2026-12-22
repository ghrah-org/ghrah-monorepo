import logging
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from ghrah.legacy.agents.entity.model_usage import TokenUsage
from ghrah_subject.agent_runtime.endpoint_options import CHAT
from ghrah_subject.agent_runtime.model_receipts import read_usage
from ghrah_subject.agent_runtime.models import EndpointModel
from ghrah_subject.agent_runtime.project_model import generate_step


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


@pytest.mark.parametrize(
    ("finish_reason", "arguments", "error", "diagnostic"),
    [
        ("length", '{"path":"."}', "MODEL_INCOMPLETE", "finish=length"),
        ("tool_calls", '{"path":', "INVALID_MODEL_OUTPUT", "cause=JSONDecodeError"),
    ],
)
@pytest.mark.parametrize("log_requests", [False, True])
async def test_failed_model_step_records_correlatable_diagnostics_without_output(
    finish_reason, arguments, error, diagnostic, caplog, log_requests, monkeypatch, tmp_path
):
    if log_requests:
        monkeypatch.setenv("GHRAH_MODEL_REQUEST_LOG", str(tmp_path / "model.log"))
    else:
        monkeypatch.delenv("GHRAH_MODEL_REQUEST_LOG", raising=False)
    caplog.set_level(logging.INFO, logger="ghrah_subject.agent_runtime.models")

    @asynccontextmanager
    async def post(*_args, **_kwargs):
        result = {
            "choices": [
                {
                    "finish_reason": finish_reason,
                    "message": {
                        "content": "模型原文留在传输边界",
                        "tool_calls": [
                            {
                                "type": "function",
                                "id": "call_example",
                                "function": {"name": "list_directory", "arguments": arguments},
                            }
                        ],
                    },
                }
            ],
            "usage": {"prompt_tokens": 8, "completion_tokens": 5},
        }
        yield SimpleNamespace(status=200, json=AsyncMock(return_value=result))

    model = object.__new__(EndpointModel)
    model.session = SimpleNamespace(post=post)
    model.model = "test"
    model.format = CHAT
    model.parameters = {}
    model.supports_tool_calls = True
    model.token_limits = model.url = model.headers = model.query = model.timeout = None
    reply = await generate_step(
        model,
        "test",
        {
            "call_id": "step-example",
            "purpose": "dialogue",
            "messages": [{"role": "user", "text": "列目录"}],
            "tools": [{"name": "list_directory", "description": "", "parameters": {}}],
        },
        AsyncMock(),
    )
    assert reply.value["error"] == error and reply.value["text"] is None
    assert reply.value["usage"]["output_tokens"] == 5
    assert "tool_calls" not in reply.value
    assert "call_id=step-example" in caplog.text and diagnostic in caplog.text
    assert ("模型调用实际请求" in caplog.text) == log_requests
    assert ('"content": "列目录"' in caplog.text) == log_requests
    assert ('"name": "list_directory"' in caplog.text) == log_requests
    assert "模型原文留在传输边界" not in caplog.text and arguments not in caplog.text
