"""OpenAI 兼容 Chat Completions 的受管模型传输适配器。"""

from __future__ import annotations

from typing import Any

import httpx2 as httpx

from .models import ModelRequest, ModelResult, TransportError

_MAX_USAGE_NUMBER = 1_000_000_000


def _integer(value: object) -> int | None:
    if isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= _MAX_USAGE_NUMBER:
        return value
    return None


def _usage(raw: object) -> dict[str, int]:
    if not isinstance(raw, dict):
        return {}
    result: dict[str, int] = {}
    input_tokens = _integer(raw.get("prompt_tokens"))
    output_tokens = _integer(raw.get("completion_tokens"))
    if input_tokens is not None:
        result["input_tokens"] = input_tokens
    if output_tokens is not None:
        result["output_tokens"] = output_tokens
    total = _integer(raw.get("total_tokens"))
    if total is None and input_tokens is not None and output_tokens is not None:
        total = input_tokens + output_tokens
    if total is not None:
        result["total_tokens"] = total
    return result


class ChatCompletionsTransport:
    """把脱敏后的受管请求翻译为 Chat Completions，不记录密钥或原始错误正文。"""

    def __init__(
        self,
        client: httpx.AsyncClient,
        url: str,
        model: str,
        *,
        api_key: str | None = None,
    ) -> None:
        """绑定由平台持有的异步客户端、HTTP(S) 地址、模型名与可选密钥。"""
        address = httpx.URL(url)
        if address.scheme not in {"http", "https"} or not address.host or not model.strip():
            raise ValueError("模型传输须配置 HTTP(S) 地址和非空模型名")
        if api_key is not None and not api_key:
            raise ValueError("模型密钥配置不能是空字符串")
        self._client = client
        self._url = address
        self._model = model
        self._headers = {"Authorization": f"Bearer {api_key}"} if api_key is not None else {}

    async def complete(self, request: ModelRequest, *, invocation_id: str) -> ModelResult:
        """执行一次结构化或纯文本补全；超时交给网关预算，不在适配器内重试。"""
        body: dict[str, Any] = {
            "model": self._model,
            "messages": [
                {"role": "system", "content": request.system_prompt},
                {"role": "user", "content": request.user_content},
            ],
            "max_completion_tokens": request.max_output_tokens,
        }
        if request.response_schema is not None:
            body["response_format"] = {
                "type": "json_schema",
                "json_schema": {
                    "name": "ghrah_managed_response",
                    "schema": request.response_schema,
                },
            }
        try:
            response = await self._client.post(
                self._url, json=body, headers=self._headers, timeout=None
            )
        except (TimeoutError, httpx.TimeoutException) as exc:
            raise TransportError("MODEL_TIMEOUT", "模型端点响应超时", retryable=True) from exc
        except httpx.HTTPError as exc:
            raise TransportError("MODEL_UNAVAILABLE", "模型端点连接失败", retryable=True) from exc
        if response.status_code >= 400:
            if response.status_code == 429:
                raise TransportError(
                    "MODEL_BUDGET_EXCEEDED", "模型端点限流或预算不足", retryable=True
                )
            if response.status_code >= 500:
                raise TransportError("MODEL_UNAVAILABLE", "模型端点暂时不可用", retryable=True)
            raise TransportError("MODEL_FAILED", f"模型端点拒绝请求（HTTP {response.status_code}）")
        try:
            payload = response.json()
        except ValueError as exc:
            raise TransportError("MODEL_FAILED", "模型端点返回了非 JSON 响应") from exc
        if not isinstance(payload, dict):
            raise TransportError("MODEL_FAILED", "模型端点返回了无效结构")
        choices = payload.get("choices")
        if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
            raise TransportError("MODEL_FAILED", "模型响应缺少候选结果")
        choice = choices[0]
        provider_model = payload.get("model")
        model = (
            provider_model
            if isinstance(provider_model, str) and 0 < len(provider_model) <= 256
            else self._model
        )
        if choice.get("finish_reason") == "length":
            raise TransportError("MODEL_FAILED", "模型输出达到长度上限而不完整", model=model)
        message = choice.get("message")
        text = message.get("content") if isinstance(message, dict) else None
        if not isinstance(text, str) or not text.strip():
            raise TransportError("MODEL_FAILED", "模型响应缺少可用文本", model=model)
        return ModelResult(
            status="succeeded",
            output_text=text,
            model=model,
            usage=_usage(payload.get("usage")),
        )
