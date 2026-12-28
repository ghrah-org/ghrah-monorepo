"""Responses 适配器的线上字段映射、错误归类与凭据边界。"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable

import httpx2 as httpx
import pytest
from ghrah_model_gateway import ModelRequest, ResponsesTransport, TransportError

Handler = Callable[[httpx.Request], Awaitable[httpx.Response] | httpx.Response]


def make_request(**overrides: object) -> ModelRequest:
    values: dict[str, object] = {
        "purpose": "evolution.propose.v1",
        "system_prompt": "只返回 JSON。",
        "user_content": "审阅材料。",
        "max_output_tokens": 128,
        "timeout_seconds": 5,
    }
    values.update(overrides)
    return ModelRequest(**values)  # type: ignore[arg-type]


@pytest.mark.asyncio
async def test_posts_responses_request_and_reads_message_output() -> None:
    captured: list[httpx.Request] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(
            200,
            json={
                "model": "endpoint-model-a",
                "status": "completed",
                "output": [
                    {"type": "reasoning", "summary": []},
                    {
                        "type": "message",
                        "role": "assistant",
                        "content": [{"type": "output_text", "text": "终稿"}],
                    },
                ],
                "usage": {"input_tokens": 21, "output_tokens": 8, "total_tokens": 29},
            },
            request=request,
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        transport = ResponsesTransport(
            client,
            "https://model.invalid/v1/responses",
            "configured-model",
            api_key="secret",
        )
        result = await transport.complete(make_request(), invocation_id="minv_test")
    assert result.status == "succeeded"
    assert result.output_text == "终稿"
    assert result.model == "endpoint-model-a"
    assert result.usage == {"input_tokens": 21, "output_tokens": 8, "total_tokens": 29}
    assert len(captured) == 1
    sent = captured[0]
    assert str(sent.url) == "https://model.invalid/v1/responses"
    assert sent.headers["authorization"] == "Bearer secret"
    body = json.loads(sent.content)
    assert body == {
        "model": "configured-model",
        "instructions": "只返回 JSON。",
        "input": "审阅材料。",
        "max_output_tokens": 128,
    }


@pytest.mark.asyncio
async def test_text_output_direct_field_avoids_authorization_without_key() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, json={"output_text": "ok", "usage": {"input_tokens": 3}}, request=request
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        transport = ResponsesTransport(client, "http://localhost:9999/v1/responses", "m")
        result = await transport.complete(make_request(), invocation_id="id")
    assert result.output_text == "ok"
    assert result.model == "m"
    assert result.usage == {"input_tokens": 3}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status_code", "code", "retryable"),
    [
        (429, "MODEL_BUDGET_EXCEEDED", True),
        (503, "MODEL_UNAVAILABLE", True),
        (401, "MODEL_FAILED", False),
    ],
)
async def test_http_failures_map_to_non_leaking_errors(
    status_code: int, code: str, retryable: bool
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status_code, text="provider-secret-body", request=request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        transport = ResponsesTransport(client, "https://model.invalid/v1/responses", "m")
        with pytest.raises(TransportError) as caught:
            await transport.complete(make_request(), invocation_id="id")
    assert caught.value.code == code
    assert caught.value.retryable is retryable
    assert "provider-secret-body" not in caught.value.message


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "payload",
    [
        None,
        {"output": []},
        {"status": "incomplete", "output": [{"type": "message", "content": "partial"}]},
        {"output": [{"type": "message", "content": [{"type": "output_text", "text": "  "}]}]},
        {"output_text": ["unexpected"]},
    ],
)
async def test_malformed_or_incomplete_output_never_becomes_success(payload: object) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=payload, request=request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        transport = ResponsesTransport(client, "https://model.invalid/v1/responses", "m")
        with pytest.raises(TransportError) as caught:
            await transport.complete(make_request(), invocation_id="id")
    assert caught.value.code == "MODEL_FAILED"
    assert caught.value.retryable is False


def test_rejects_non_http_destination_and_empty_configuration() -> None:
    client = httpx.AsyncClient()
    try:
        with pytest.raises(ValueError):
            ResponsesTransport(client, "file:///tmp/model", "m")
        with pytest.raises(ValueError):
            ResponsesTransport(client, "https://model.invalid", " ")
        with pytest.raises(ValueError):
            ResponsesTransport(client, "https://model.invalid", "m", api_key="")
    finally:
        import asyncio

        asyncio.run(client.aclose())
