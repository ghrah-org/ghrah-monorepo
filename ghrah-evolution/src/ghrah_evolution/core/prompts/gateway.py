# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""把演化提示词接入受管模型网关，不在业务域保存厂商密钥。"""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
from typing import Any
from uuid import uuid4

from ghrah_evolution.core.prompts.chat import ChatFormat, ChatMessage, LLMResponse, TextBlock

__all__ = ["GatewayChatFormat"]

_PURPOSE = "evolution.propose.v1"


class GatewayChatFormat(ChatFormat):
    """一次演化模型调用对应一条受管网关记录，并等待其终态。"""

    def __init__(
        self,
        store_path: str | Path,
        *,
        purpose: str = _PURPOSE,
        url: str | None = None,
        model: str | None = None,
        api_key_env: str | None = None,
        api_key: str | None = None,
        api_format: str = "openai.chat_completions",
        max_output_tokens: int = 8192,
        timeout_seconds: int = 120,
        transport: Any | None = None,
    ) -> None:
        """绑定网关数据库与传输器；测试可注入不访问网络的传输器。"""
        if api_format not in {"openai.chat_completions", "openai.responses"}:
            raise ValueError(f"不支持的模型接口格式: {api_format}")
        self._store_path = Path(store_path)
        self._purpose = purpose
        self._url = url
        self._model = model or "managed-model"
        self._api_key_env = api_key_env
        self._api_key = api_key
        self._api_format = api_format
        self._max_output_tokens = max_output_tokens
        self._timeout_seconds = timeout_seconds
        self._transport = transport

    @property
    def model(self) -> str:
        """返回配置的受管模型名。"""
        return self._model

    async def generate(
        self, messages: list[ChatMessage], tools: list[Any] | None = None
    ) -> LLMResponse:
        """提交一次调用并推进网关执行队列，返回成功文本或明确失败。"""
        del tools
        from ghrah_model_gateway import GatewayStore, ManagedModelGateway, ModelRequest

        system_parts = [message.text for message in messages if message.role == "system"]
        dialogue: list[str] = []
        for message in messages:
            if message.role == "system":
                continue
            label = "assistant" if message.role in {"assistant", "ai"} else "user"
            dialogue.append(f"[{label}]\n{message.text}")
        system_prompt = "\n\n".join(part for part in system_parts if part) or "(无额外系统提示)"
        user_content = "\n\n".join(dialogue).strip() or "(空对话)"
        request = ModelRequest(
            purpose=self._purpose,
            system_prompt=system_prompt,
            user_content=user_content,
            max_output_tokens=self._max_output_tokens,
            timeout_seconds=self._timeout_seconds,
        )
        client: Any | None = None
        transport = self._transport
        if transport is None:
            if not self._url:
                raise RuntimeError("未配置模型网关传输器或模型端点 URL")
            import httpx2

            client = httpx2.AsyncClient()
            api_key = self._api_key or (
                os.environ.get(self._api_key_env) if self._api_key_env else None
            )
            from ghrah_model_gateway import ChatCompletionsTransport, ResponsesTransport

            transport_type = (
                ResponsesTransport
                if self._api_format == "openai.responses"
                else ChatCompletionsTransport
            )
            transport = transport_type(client, self._url, self._model, api_key=api_key)
        store = GatewayStore(self._store_path)
        try:
            store.initialize()
            gateway = ManagedModelGateway(
                store, transport, allowed_purposes=frozenset({self._purpose})
            )
            key = f"evolution:{self._purpose}:{uuid4().hex}"
            invocation = await gateway.submit(key, request)
            deadline = asyncio.get_running_loop().time() + self._timeout_seconds + 15
            while invocation.status in {"queued", "running"}:
                if asyncio.get_running_loop().time() >= deadline:
                    raise RuntimeError("模型网关调用等待超时")
                worked = await gateway.execute_next()
                invocation = await gateway.get(invocation.invocation_id)
                if not worked and invocation.status in {"queued", "running"}:
                    await asyncio.sleep(0.05)
            if invocation.status != "succeeded" or not invocation.output_text:
                code = invocation.error_code or invocation.status
                raise RuntimeError(f"受管模型调用未成功: {code}")
            return LLMResponse(
                content_blocks=[TextBlock(text=invocation.output_text)],
                model=invocation.model or self._model,
            )
        finally:
            store.close()
            if client is not None:
                await client.aclose()
