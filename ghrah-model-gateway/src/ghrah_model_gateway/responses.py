"""OpenAI 兼容 Responses 的受管模型传输适配器。"""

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
    for key in ("input_tokens", "output_tokens", "total_tokens"):
        value = _integer(raw.get(key))
        if value is not None:
            result[key] = value
    if "total_tokens" not in result and {"input_tokens", "output_tokens"} <= result.keys():
        result["total_tokens"] = result["input_tokens"] + result["output_tokens"]
    return result


def _output_text(payload: dict[str, Any]) -> str | None:
    direct = payload.get("output_text")
    if isinstance(direct, str) and direct.strip():
        return direct
    output = payload.get("output")
    if not isinstance(output, list):
        return None
    parts: list[str] = []
    for item in output:
        if not isinstance(item, dict) or item.get("type") != "message":
            continue
        content = item.get("content")
        if isinstance(content, str):
            parts.append(content)
            continue
        if not isinstance(content, list):
            continue
        for part in content:
            if not isinstance(part, dict) or part.get("type") not in {"output_text", "text"}:
                continue
            text = part.get("text")
            if isinstance(text, str):
                parts.append(text)
    return "".join(parts)


class ResponsesTransport:
    """把脱敏后的受管请求翻译为 Responses，不记录密钥或原始错误正文。"""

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
        """执行一次 Responses 补全；超时与重试预算交给网关。"""
        del invocation_id
        body: dict[str, Any] = {
            "model": self._model,
            "instructions": request.system_prompt,
            "input": request.user_content,
            "max_output_tokens": request.max_output_tokens,
        }
        if request.response_schema is not None:
            body["text"] = {
                "format": {
                    "type": "json_schema",
                    "name": "ghrah_managed_response",
                    "schema": request.response_schema,
                }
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
        provider_model = payload.get("model")
        model = (
            provider_model
            if isinstance(provider_model, str) and 0 < len(provider_model) <= 256
            else self._model
        )
        if payload.get("status") in {"incomplete", "failed", "cancelled"}:
            raise TransportError("MODEL_FAILED", "模型响应未完整完成", model=model)
        text = _output_text(payload)
        if not text or not text.strip():
            raise TransportError("MODEL_FAILED", "模型响应缺少可用文本", model=model)
        return ModelResult(
            status="succeeded",
            output_text=text,
            model=model,
            usage=_usage(payload.get("usage")),
        )
