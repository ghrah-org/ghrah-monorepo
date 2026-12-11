"""无 Room 的受管 Core 从配置的 Chat Completions 端点获取模型步骤。"""

from uuid import uuid4

import httpx2 as httpx
from ghrah.ability.records import BoundTool
from ghrah.agents.model_tool_wire import chat_dialogue, read_chat_calls, tool_definition
from ghrah.agents.model_usage import MeteredReply, TokenUsage
from ghrah.agents.turn_state import ModelInput
from ghrah.chat.actor import MAX_REPLY_BYTES, ModelError
from ghrah.validation import encoded_size


class ChatModel:
    """把 Core 决定的文本、工具及原回执交给静态配置的模型端点。"""

    managed_tool_calls = supports_tool_calls = supports_conversation = True

    def __init__(self, client: httpx.AsyncClient, url: str, name: str) -> None:
        endpoint = httpx.URL(url)
        if endpoint.scheme not in {"http", "https"} or not endpoint.host or not name:
            raise ValueError("Core 模型须配置 HTTP(S) 端点和模型名")
        self._client, self._url, self._name = client, endpoint, name

    async def step(
        self, inputs: tuple[ModelInput, ...], tools: tuple[BoundTool, ...]
    ) -> MeteredReply:
        """运行一个没有外部分配调用编号的模型步骤。"""
        return await self.step_for_turn(inputs, tools, uuid4().hex)

    async def step_for_turn(
        self, inputs: tuple[ModelInput, ...], tools: tuple[BoundTool, ...], call_id: str
    ) -> MeteredReply:
        """保留 Core 的调用编号和 Chat Completions 的结构化回执。"""
        body = {"model": self._name, "messages": chat_dialogue(inputs)}
        if tools:
            body["tools"] = [
                {"type": "function", "function": tool_definition(tool)} for tool in tools
            ]
        try:
            response = await self._client.post(self._url, json=body)
            response.raise_for_status()
            result = response.json()
        except httpx.TimeoutException as exc:
            raise ModelError("MODEL_TIMEOUT") from exc
        except (httpx.HTTPError, ValueError) as exc:
            raise ModelError("MODEL_UNAVAILABLE") from exc
        try:
            choice = result["choices"][0]
            if choice.get("finish_reason") == "length":
                raise ModelError("MODEL_INCOMPLETE")
            message = choice["message"]
            calls = read_chat_calls(message) if message.get("tool_calls") else ()
            text = message.get("content")
            if not calls and (not isinstance(text, str) or not text.strip()):
                raise ModelError("INVALID_MODEL_OUTPUT")
            if isinstance(text, str) and encoded_size(text) > MAX_REPLY_BYTES:
                raise ModelError("REPLY_TOO_LARGE")
            usage = result.get("usage") or {}
            measured = TokenUsage.from_wire(
                {
                    "input_tokens": usage.get("prompt_tokens"),
                    "output_tokens": usage.get("completion_tokens"),
                }
            )
        except (AttributeError, KeyError, IndexError, TypeError, UnicodeError) as exc:
            raise ModelError("INVALID_MODEL_OUTPUT") from exc
        return MeteredReply(call_id, "core", self._name, text, None, measured, calls)
