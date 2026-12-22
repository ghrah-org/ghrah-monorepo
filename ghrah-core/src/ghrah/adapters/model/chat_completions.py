"""把 Core 的模型步骤翻译为 Chat Completions HTTP 请求。"""

import asyncio
from uuid import uuid4

import httpx2 as httpx
from ghrah.legacy.ability.records import BoundTool
from ghrah.legacy.agents.entity.branch_compaction_queue import BranchCompactionLease
from ghrah.legacy.agents.entity.model_options import ModelOptions
from ghrah.legacy.agents.entity.model_usage import (
    MeteredReply,
    TokenUsage,
)
from ghrah.legacy.agents.entity.turn_state import ModelInput
from ghrah.legacy.agents.service.model_tool_wire import (
    chat_dialogue,
    read_chat_calls,
    tool_definition,
)
from ghrah.legacy.agents.service.scheduler import RunExecution
from ghrah.legacy.agents.service.turn_signal import TurnSignal
from ghrah.legacy.chat.actor import (
    MAX_REPLY_BYTES,
    ModelError,
)
from ghrah.legacy.communication.records import DeliveryClaim
from ghrah.legacy.validation import encoded_size


class ChatModel:
    """把 Core 决定的文本、工具及原回执交给静态配置的模型端点。"""

    managed_tool_calls = supports_tool_calls = supports_conversation = True

    def __init__(
        self,
        client: httpx.AsyncClient,
        url: str,
        name: str,
        *,
        options: ModelOptions = ModelOptions(),
        timeout: float = 30,
        endpoint: str | None = None,
    ) -> None:
        self._options = options
        self._timeout = timeout
        self._endpoint = endpoint
        address = httpx.URL(url)
        if address.scheme not in {"http", "https"} or not address.host or not name:
            raise ValueError("Core 模型须配置 HTTP(S) 端点和模型名")
        self._client, self._url, self._name = client, address, name

    def configured(self, endpoint: str | None, options: ModelOptions, timeout: float) -> ChatModel:
        """同一服务的并发请求各自使用领取时的分支配置。"""
        return ChatModel(
            self._client,
            str(self._url),
            self._name,
            options=options,
            timeout=timeout,
            endpoint=endpoint,
        )

    async def step(
        self, inputs: tuple[ModelInput, ...], tools: tuple[BoundTool, ...]
    ) -> MeteredReply:
        """运行一个没有外部分配调用编号的模型步骤。"""
        return await self.step_for_turn(inputs, tools, uuid4().hex)

    async def step_for_turn(
        self, inputs: tuple[ModelInput, ...], tools: tuple[BoundTool, ...], call_id: str
    ) -> MeteredReply:
        """保留 Core 的调用编号和 Chat Completions 的结构化回执。"""
        if self._endpoint not in (None, self._name):
            raise ModelError("MODEL_CONFIGURATION_UNAVAILABLE")
        body = {"model": self._name, "messages": chat_dialogue(inputs)}
        body.update(
            self._options.model_dump(
                include={"temperature", "top_p", "top_k", "reasoning_effort"}, exclude_none=True
            )
        )
        if self._options.max_output_tokens is not None:
            body["max_completion_tokens"] = self._options.max_output_tokens
        if tools:
            body["tools"] = [
                {"type": "function", "function": tool_definition(tool)} for tool in tools
            ]
        try:
            async with asyncio.timeout(self._timeout if self._timeout >= 0 else None):
                response = await self._client.post(self._url, json=body, timeout=None)
            response.raise_for_status()
            result = response.json()
        except (TimeoutError, httpx.TimeoutException) as exc:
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


class ChatExecution(RunExecution[ChatModel]):
    """为每次领取使用不可变的分支配置。"""

    async def execute(self, claim: DeliveryClaim, signal: TurnSignal) -> None:
        """按领取的配置运行一个对话轮次。"""
        cfg = claim.configuration.configuration
        model = self._model.configured(
            cfg.model_endpoint, cfg.model_options, cfg.communication_timeout
        )
        channel = self._human_input if claim.turn.message.room is None else None
        await self._core.run_claim(claim, model, signal, human_input=channel)

    async def compact(self, lease: BranchCompactionLease) -> None:
        """压缩同样遵循领取时的端点和超时。"""
        model = self._model.configured(
            *lease.model_options.compaction_target(lease.model_endpoint),
            lease.communication_timeout,
        )
        await self._core.branch_compactions.compact(lease, model)
