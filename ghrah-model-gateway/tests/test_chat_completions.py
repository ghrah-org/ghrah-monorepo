"""Chat Completions 适配器的线上字段映射、错误归类和凭据边界。"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable

import httpx2 as httpx
import pytest
from ghrah_model_gateway import ModelRequest, TransportError
from ghrah_model_gateway.chat_completions import ChatCompletionsTransport

Handler = Callable[[httpx.Request], Awaitable[httpx.Response] | httpx.Response]


def make_request(**overrides: object) -> ModelRequest:
    values: dict[str, object] = {
        "purpose": "quality.skill.review.v1",
        "system_prompt": "只返回 JSON。",
        "user_content": "审阅材料。",
        "response_schema": {"type": "object", "properties": {"ok": {"type": "boolean"}}},
        "max_output_tokens": 128,
        "timeout_seconds": 5,
    }
    values.update(overrides)
    return ModelRequest(**values)  # type: ignore[arg-type]


@pytest.mark.asyncio
async def test_posts_bounded_request_and_normalizes_response() -> None:
    captured: list[httpx.Request] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(
            200,
            json={
                "model": "endpoint-model-a",
                "choices": [
                    {
                        "finish_reason": "stop",
                        "message": {"role": "assistant", "content": '{"ok":true}'},
                    }
                ],
                "usage": {"prompt_tokens": 21, "completion_tokens": 8, "total_tokens": 29},
            },
            request=request,
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        transport = ChatCompletionsTransport(
            client,
            "https://model.invalid/v1/chat/completions",
            "configured-model",
            api_key="secret",
        )
        result = await transport.complete(make_request(), invocation_id="minv_test")
    assert result.status == "succeeded"
    assert result.output_text == '{"ok":true}'
    assert result.model == "endpoint-model-a"
    assert result.usage == {"input_tokens": 21, "output_tokens": 8, "total_tokens": 29}
    assert len(captured) == 1
    sent = captured[0]
    assert str(sent.url) == "https://model.invalid/v1/chat/completions"
    assert sent.headers["authorization"] == "Bearer secret"
    body = json.loads(sent.content)
    assert body["model"] == "configured-model"
    assert body["max_completion_tokens"] == 128
    assert body["messages"] == [
        {"role": "system", "content": "只返回 JSON。"},
        {"role": "user", "content": "审阅材料。"},
    ]
    assert body["response_format"] == {
        "type": "json_schema",
        "json_schema": {
            "name": "ghrah_managed_response",
            "schema": {"type": "object", "properties": {"ok": {"type": "boolean"}}},
        },
    }


@pytest.mark.asyncio
async def test_plain_text_request_does_not_force_structured_output() -> None:
    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(
            200,
            json={"choices": [{"finish_reason": "stop", "message": {"content": "ok"}}]},
            request=request,
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        transport = ChatCompletionsTransport(
            client, "http://localhost:9999/v1/chat/completions", "m"
        )
        result = await transport.complete(make_request(response_schema=None), invocation_id="id")
    body = json.loads(captured[0].content)
    assert "response_format" not in body
    assert "authorization" not in captured[0].headers
    assert result.output_text == "ok"
    assert result.model == "m"
    assert result.usage == {}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status_code", "code", "retryable"),
    [
        (429, "MODEL_BUDGET_EXCEEDED", True),
        (503, "MODEL_UNAVAILABLE", True),
        (401, "MODEL_FAILED", False),
    ],
)
async def test_http_failures_map_to_stable_non_leaking_errors(
    status_code: int, code: str, retryable: bool
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status_code, text="provider-secret-body", request=request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        transport = ChatCompletionsTransport(
            client, "https://model.invalid/v1/chat/completions", "m"
        )
        with pytest.raises(TransportError) as caught:
            await transport.complete(make_request(), invocation_id="id")
    assert caught.value.code == code
    assert caught.value.retryable is retryable
    assert "provider-secret-body" not in caught.value.message


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "exc",
    [
        httpx.ReadTimeout("slow"),
        httpx.ConnectError("offline"),
        httpx.RemoteProtocolError("broken"),
    ],
)
async def test_transport_exceptions_are_classified(exc: httpx.HTTPError) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise exc

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        transport = ChatCompletionsTransport(
            client, "https://model.invalid/v1/chat/completions", "m"
        )
        with pytest.raises(TransportError) as caught:
            await transport.complete(make_request(), invocation_id="id")
    expected = "MODEL_TIMEOUT" if isinstance(exc, httpx.TimeoutException) else "MODEL_UNAVAILABLE"
    assert caught.value.code == expected
    assert caught.value.retryable is True


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "payload",
    [
        None,
        {"choices": []},
        {"choices": [{"finish_reason": "length", "message": {"content": "partial"}}]},
        {"choices": [{"finish_reason": "stop", "message": {"content": "   "}}]},
        {"choices": [{"finish_reason": "stop", "message": {"content": ["unexpected"]}}]},
    ],
)
async def test_malformed_or_incomplete_provider_output_never_becomes_success(
    payload: object,
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=payload, request=request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        transport = ChatCompletionsTransport(
            client, "https://model.invalid/v1/chat/completions", "m"
        )
        with pytest.raises(TransportError) as caught:
            await transport.complete(make_request(), invocation_id="id")
    assert caught.value.code == "MODEL_FAILED"
    assert caught.value.retryable is False


def test_rejects_non_http_destination_and_empty_configuration() -> None:
    client = httpx.AsyncClient()
    try:
        with pytest.raises(ValueError):
            ChatCompletionsTransport(client, "file:///tmp/model", "m")
        with pytest.raises(ValueError):
            ChatCompletionsTransport(client, "https://model.invalid", " ")
        with pytest.raises(ValueError):
            ChatCompletionsTransport(client, "https://model.invalid", "m", api_key="")
    finally:
        # 同步测试中仅构造配置，不发起真实连接；client 会在事件循环外显式关闭。
        import asyncio

        asyncio.run(client.aclose())
