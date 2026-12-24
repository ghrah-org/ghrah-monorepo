# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""OpenAI 兼容的模型客户端：把本模块的对话块映射到真实 HTTP 请求。

支持两种 wire 格式：

- ``openai.chat_completions``：``POST {base_url}/chat/completions``；
- ``openai.responses``：``POST {base_url}/responses``，保留原始输出项（含推理项），
  下一轮按 ``responses_output`` 原样回放，避免多轮工具调用丢失不透明推理上下文。

客户端每次生成使用一个短生命周期的 ``httpx.AsyncClient``，不持有跨任务连接；
取消直接向上抛出，HTTP/协议错误转成带状态码的 :class:`QualityEngineError`。
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import httpx
from ghrah.subject.quality.engine.chat import ChatFormat, ChatMessage, LLMResponse
from ghrah.subject.quality.engine.openai_wire import (
    CHAT_COMPLETIONS,
    RESPONSES,
    SUPPORTED_FORMATS,
    chat_messages,
    normalise_base_url,
    parse_chat,
    parse_responses,
    responses_input,
    responses_tools,
    tool_schemas,
)
from ghrah.subject.quality.errors import QualityEngineError

__all__ = [
    "CHAT_COMPLETIONS",
    "RESPONSES",
    "SUPPORTED_FORMATS",
    "OpenAIChatClient",
    "create_openai_client",
]

_DEFAULT_TIMEOUT_S = 300.0
_MAX_ERROR_BODY = 1200


class OpenAIChatClient(ChatFormat):
    """基于 httpx 的 OpenAI 兼容 ChatFormat 实现。

    Args:
        base_url: API 根地址（如 ``https://host/v1``）；已带端点路径时自动归一
        api_key: Bearer 密钥；为空时不发送 Authorization
        model: 实际模型名
        api_format: ``openai.chat_completions`` 或 ``openai.responses``
        temperature: 采样温度；``None`` 不发送该字段
        timeout_s: 单次 HTTP 请求超时（秒）
        connection_options: 端点连接选项；仅识别 ``headers`` / ``extra_headers``
        http_transport: 测试注入的 httpx transport；生产保持 ``None``
    """

    def __init__(
        self,
        *,
        base_url: str,
        api_key: str | None = None,
        model: str,
        api_format: str = CHAT_COMPLETIONS,
        temperature: float | None = None,
        timeout_s: float = _DEFAULT_TIMEOUT_S,
        connection_options: Mapping[str, Any] | None = None,
        http_transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        super().__init__()
        if api_format not in SUPPORTED_FORMATS:
            raise ValueError(f"不支持的模型 API 格式: {api_format}")
        if not model:
            raise ValueError("模型端点缺少模型名")
        self._api_format = api_format
        self._url = normalise_base_url(base_url, api_format)
        self._api_key = (api_key or "").strip()
        self._model = model
        self._temperature = temperature
        self._timeout_s = float(timeout_s)
        self._transport = http_transport
        self._extra_headers = self._read_headers(connection_options)

    @staticmethod
    def _read_headers(options: Mapping[str, Any] | None) -> dict[str, str]:
        """从连接选项里读取附加请求头。"""

        if not isinstance(options, Mapping):
            return {}
        headers: dict[str, str] = {}
        for key in ("headers", "extra_headers"):
            raw = options.get(key)
            if isinstance(raw, Mapping):
                headers.update({str(k): str(v) for k, v in raw.items()})
        return headers

    @property
    def model(self) -> str:
        """实际模型名。"""

        return self._model

    @property
    def api_format(self) -> str:
        """wire 格式标识。"""

        return self._api_format

    @property
    def url(self) -> str:
        """实际请求的完整 URL。"""

        return self._url

    def _build_payload(
        self, messages: list[ChatMessage], tools: list[dict[str, Any]]
    ) -> dict[str, Any]:
        """按 wire 格式构造请求体。"""

        wire_tools = tool_schemas(tools)
        if self._api_format == CHAT_COMPLETIONS:
            payload: dict[str, Any] = {
                "model": self._model,
                "messages": chat_messages(messages),
                "stream": False,
            }
            if wire_tools:
                payload["tools"] = wire_tools
                payload["tool_choice"] = "auto"
        else:
            items, instructions = responses_input(messages)
            payload = {"model": self._model, "input": items, "stream": False}
            if instructions:
                payload["instructions"] = instructions
            if wire_tools:
                payload["tools"] = responses_tools(wire_tools)
                payload["tool_choice"] = "auto"
        if self._temperature is not None:
            payload["temperature"] = self._temperature
        return payload

    def _headers(self) -> dict[str, str]:
        """构造本次请求的请求头。"""

        headers = {"Accept": "application/json", "Content-Type": "application/json"}
        headers.update(self._extra_headers)
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"
        return headers

    async def generate(
        self,
        messages: list[ChatMessage],
        tools: list[dict[str, Any]] | None = None,
    ) -> LLMResponse:
        """向真实模型端点发一轮请求并解析回复。

        Raises:
            QualityEngineError: HTTP 失败、超时、响应不是合法 JSON 或协议形状不符
            asyncio.CancelledError: 调用方取消时原样向上传播
        """

        payload = self._build_payload(messages, list(tools or self._tools))
        timeout = httpx.Timeout(self._timeout_s)
        try:
            async with httpx.AsyncClient(timeout=timeout, transport=self._transport) as client:
                response = await client.post(self._url, json=payload, headers=self._headers())
        except httpx.TimeoutException as exc:
            raise QualityEngineError(f"模型请求超时（{self._timeout_s:g}s）: {self._url}") from exc
        except httpx.HTTPError as exc:
            raise QualityEngineError(f"模型请求失败: {type(exc).__name__}: {exc}") from exc
        if response.status_code >= 400:
            body = response.text[:_MAX_ERROR_BODY].replace("\n", " ")
            raise QualityEngineError(
                f"模型返回 HTTP {response.status_code}: {body or response.reason_phrase}"
            )
        try:
            data = response.json()
        except ValueError as exc:
            raise QualityEngineError(f"模型响应不是合法 JSON: {response.text[:300]!r}") from exc
        if not isinstance(data, dict):
            raise QualityEngineError("模型响应不是 JSON 对象")
        if data.get("error"):
            raise QualityEngineError(f"模型返回错误: {data['error']}")
        if self._api_format == CHAT_COMPLETIONS:
            return parse_chat(data)
        return parse_responses(data)


def create_openai_client(
    *,
    base_url: str,
    api_key: str | None = None,
    model: str,
    api_format: str = CHAT_COMPLETIONS,
    temperature: float | None = None,
    timeout_s: float = _DEFAULT_TIMEOUT_S,
    connection_options: Mapping[str, Any] | None = None,
    http_transport: httpx.AsyncBaseTransport | None = None,
) -> OpenAIChatClient:
    """构造 OpenAI 兼容客户端，供服务装配层与测试共用。"""

    return OpenAIChatClient(
        base_url=base_url,
        api_key=api_key,
        model=model,
        api_format=api_format,
        temperature=temperature,
        timeout_s=timeout_s,
        connection_options=connection_options,
        http_transport=http_transport,
    )
