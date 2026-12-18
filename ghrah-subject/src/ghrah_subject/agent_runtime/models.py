"""现有 Agentconf 端点的最小文本适配。"""

import asyncio
import json
import logging
import math
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from hashlib import sha256
from pathlib import Path
from urllib.parse import urlsplit

from agentconf.models.resolved import ResolvedModelEndpoint
from aiohttp import ClientConnectionError, ClientError, ClientSession, ClientTimeout
from ghrah.agents.model_options import ModelOptions
from ghrah.agents.model_tool_wire import (
    ToolDefinition,
    chat_dialogue,
    input_wire,
    read_chat_calls,
    read_responses_calls,
    responses_dialogue,
)
from ghrah.agents.turn_state import ModelInput
from ghrah.chat.actor import Message, ModelError, TextModel
from ghrah_core.project_runtime.endpoint_token_budget import (
    FALLBACK_OUTPUT_TOKENS,
    EndpointTokenLimits,
)

from .endpoint_options import CHAT, MESSAGES, RESPONSES, model_parameters
from .model_assets import MAX_MODEL_ASSET_BYTES, ReadBlock, model_content
from .model_receipts import EndpointReply, read_usage
from .settings import AgentSettings, ConfigurationError, resolve_endpoint

ENDPOINTS = {
    CHAT: ("https://api.openai.com/v1", "/chat/completions"),
    RESPONSES: ("https://api.openai.com/v1", "/responses"),
    MESSAGES: ("https://api.anthropic.com/v1", "/messages"),
}

LOGGER = logging.getLogger(__name__)


def _texts(items: list[dict], kind: str) -> str:
    return "\n".join(item["text"] for item in items if item.get("type") == kind)


def _text_history(
    messages: tuple[Message, ...], limits: EndpointTokenLimits
) -> tuple[Message, ...]:
    """固定文本 Agent 先保留系统提示与当前输入，再倒序按预算纳入完整问答。"""
    if not messages or limits.window is None:
        return messages
    start = int(messages[0].role == "system")
    turns = (len(messages) - start - 1) // 2

    def suffix(count: int) -> tuple[Message, ...]:
        return (*messages[:start], *messages[-(2 * count + 1) :])

    def fits(parts: tuple[Message, ...]) -> bool:
        request = {"messages": [input_wire(item) for item in parts]}
        return limits.measure(request, None).fits_model_context is not False

    if (
        turns < 1
        or messages[-1].role != "user"
        or any(
            messages[i].role != ("user" if (i - start) % 2 == 0 else "assistant")
            for i in range(start, len(messages))
        )
    ):
        if fits(messages):
            return messages
        raise ModelError("MODEL_CONTEXT_BUDGET_EXCEEDED")
    if not fits(suffix(0)):
        raise ModelError("MODEL_CONTEXT_BUDGET_EXCEEDED")
    low, high = 0, 1
    while fits(suffix(high)):
        if high == turns:
            return messages
        low, high = high, min(high * 2, turns)
    while high - low > 1:
        count = (low + high) // 2
        if fits(suffix(count)):
            low = count
        else:
            high = count
    return suffix(low)


class EndpointModel:
    """使用已解析的受信配置发送有限的文本请求。"""

    def __init__(
        self,
        session: ClientSession,
        endpoint: ResolvedModelEndpoint,
        *,
        managed: bool = False,
        model_options: ModelOptions | None = None,
    ) -> None:
        self.session = session
        self.model = endpoint.model.model_name
        overrides = model_options or ModelOptions()
        self.token_limits = EndpointTokenLimits.resolve(
            endpoint, overrides.context_window_tokens, overrides.max_output_tokens
        )
        if overrides.max_output_tokens is not None and self.token_limits is None:
            raise ConfigurationError("输出 Token 上限与模型端点预算不兼容")
        caps = endpoint.capabilities
        self.supports_vision = (
            caps.supports_vision if overrides.vision is None else overrides.vision
        )
        connection = endpoint.connection
        self.format = connection.api_format
        self.supports_tool_calls = (
            self.format in (CHAT, RESPONSES)
            and (caps.supports_function_calling if overrides.tools is None else overrides.tools)
            is True
        )
        if self.format not in ENDPOINTS:
            raise ConfigurationError("Agentconf 端点接口格式尚不支持文本聊天")
        reasoning = caps.supports_reasoning if overrides.reasoning is None else overrides.reasoning
        self.parameters = model_parameters(self.format, overrides, reasoning)
        default, suffix = ENDPOINTS[self.format]
        base = (connection.base_url.get_secret_value() or default).rstrip("/")
        try:
            parsed = urlsplit(base)
        except ValueError as exc:
            raise ConfigurationError("Agentconf 端点地址无效") from exc
        if (
            parsed.scheme not in {"http", "https"}
            or not parsed.hostname
            or parsed.query
            or parsed.fragment
            or parsed.username is not None
        ):
            raise ConfigurationError("Agentconf 端点地址无效")
        self.url = base if base.endswith(suffix) else base + suffix
        options = connection.connection_options.get_secret_value() or {}
        if not isinstance(options, dict) or any(
            options.get(key) is not None and not isinstance(options[key], dict)
            for key in ("default_headers", "default_query")
        ):
            raise ConfigurationError("Agentconf 端点连接选项无效")
        seconds = options.get("timeout")
        if seconds is not None and (
            type(seconds) not in (int, float) or not math.isfinite(seconds) or seconds <= 0
        ):
            raise ConfigurationError("Agentconf 端点超时配置无效")
        # 受管调用使用 Kernel 签发的步骤截止时间，端点可显式设置更短的 HTTP 超时。
        if seconds is None and not managed:
            seconds = 60
        self.timeout = ClientTimeout(total=seconds)
        self.headers = {"anthropic-version": "2023-06-01"} if self.format == MESSAGES else {}
        if connection.api_key:
            key = connection.api_key.get_secret_value()
            if self.format == MESSAGES:
                self.headers["x-api-key"] = key
            else:
                self.headers["Authorization"] = f"Bearer {key}"
        self.headers.update(options.get("default_headers") or {})
        self.query = options.get("default_query")

    def _request(self, messages: tuple[Message, ...]) -> dict:
        def wire(message: Message) -> dict:
            return {"role": message.role, "content": message.text}

        if self.format == CHAT:
            return {"model": self.model, "messages": [wire(message) for message in messages]}
        system = "\n".join(message.text for message in messages if message.role == "system")
        dialogue = [wire(message) for message in messages if message.role != "system"]
        if self.format == RESPONSES:
            body = {"model": self.model, "input": dialogue, "store": False}
            if system:
                body["instructions"] = system
            return body
        body = {"model": self.model, "messages": dialogue, "max_tokens": FALLBACK_OUTPUT_TOKENS}
        if system:
            body["system"] = system
        return body

    def _response(self, result: dict) -> str:
        if self.format == CHAT:
            message = result["choices"][0]["message"]
            return message.get("content") or message.get("refusal") or ""
        if self.format == MESSAGES:
            return _texts(result["content"], "text")
        if result.get("status", "completed") != "completed":
            raise ModelError("MODEL_INCOMPLETE")
        return "\n".join(
            _texts(item["content"], "output_text")
            for item in result["output"]
            if item.get("type") == "message"
        )

    async def generate(self, messages: tuple[Message, ...]) -> str:
        """提交一轮文本推理，保留对端错误类别。"""
        if self.token_limits is not None and self.token_limits.window is not None:
            messages = _text_history(messages, self.token_limits)
        return (await self.generate_measured(messages)).require_text()

    async def generate_with_assets(
        self, messages: tuple[Message, ...], token: str, read: ReadBlock
    ) -> str:
        """读取已授权附件，按已配置的模型接口编码图像和文本文件。"""
        return (await self.generate_measured(messages, token, read)).require_text()

    async def generate_measured(
        self, messages: tuple[Message, ...], token: str | None = None, read: ReadBlock | None = None
    ) -> EndpointReply:
        """调用模型并保留计量，即使收到的输出无法用于当前轮次。"""
        body = self._request(messages)
        dialogue = body["input"] if self.format == RESPONSES else body["messages"]
        selected = (item for item in messages if self.format == CHAT or item.role != "system")
        await self._attach_assets(list(zip(dialogue, selected, strict=True)), token, read)
        return await self._send(body)

    async def generate_tool_step(
        self,
        inputs: tuple[ModelInput, ...],
        tools: tuple[ToolDefinition, ...],
        token: str | None,
        read: ReadBlock,
    ) -> EndpointReply:
        """在已验证的 Chat Completions 或 Responses 端点续跑工具对话。"""
        if not self.supports_tool_calls:
            raise ModelError("MODEL_TOOLS_UNSUPPORTED")
        if self.format == RESPONSES:
            dialogue, instructions = responses_dialogue(inputs)
            # 仅用户消息携带附件。函数调用的可见文本会额外生成一条助手消息。
            sources = (item for item in inputs if isinstance(item, Message) and item.role == "user")
            targets = (item for item in dialogue if item.get("role") == "user")
            body = {"model": self.model, "input": dialogue, "store": False}
            if instructions:
                body["instructions"] = instructions
            if tools:
                body["tools"] = [{"type": "function", **tool} for tool in tools]
        else:
            dialogue = chat_dialogue(inputs)
            sources = (item for item in inputs if isinstance(item, Message))
            targets = (
                item for item in dialogue if item["role"] != "tool" and "tool_calls" not in item
            )
            body = {"model": self.model, "messages": dialogue}
            if tools:
                body["tools"] = [{"type": "function", "function": tool} for tool in tools]
        await self._attach_assets(list(zip(targets, sources, strict=True)), token, read)
        return await self._send(body)

    async def _attach_assets(
        self, messages: list[tuple[dict, Message]], token: str | None, read: ReadBlock | None
    ) -> None:
        with_blocks = [(target, source) for target, source in messages if source.blocks]
        if not with_blocks:
            return
        if token is None or read is None:
            raise ModelError("MODEL_ATTACHMENT_UNSUPPORTED")
        if self.supports_vision is False and any(
            block.type == "image" for _, source in with_blocks for block in source.blocks
        ):
            raise ModelError("MODEL_IMAGE_UNSUPPORTED")
        remaining = MAX_MODEL_ASSET_BYTES
        for target, source in with_blocks:
            blocks, total = await model_content(source, token, read, remaining)
            remaining -= total
            target["content"] = [self._wire_content(block) for block in blocks]

    def _wire_content(self, block: dict) -> dict:
        if self.format == CHAT:
            return block
        if block["type"] == "text":
            return {**block, "type": "input_text"} if self.format == RESPONSES else block
        uri = block["image_url"]["url"]
        if self.format == RESPONSES:
            return {"type": "input_image", "image_url": uri}
        header, data = uri.split(",", 1)
        mime = header.removeprefix("data:").removesuffix(";base64")
        return {"type": "image", "source": {"type": "base64", "media_type": mime, "data": data}}

    async def _send(self, body: dict) -> EndpointReply:
        body.update(self.parameters)
        if self.token_limits is not None:
            self.token_limits.cap_response(self.format, body)
        if os.environ.get("GHRAH_MODEL_REQUEST_LOG"):
            LOGGER.info(
                "模型调用实际请求 %s",
                json.dumps(
                    {
                        "model": self.model,
                        "messages": body.get("messages", body.get("input", [])),
                        "tools": body.get("tools", body.get("functions", [])),
                    },
                    ensure_ascii=False,
                    default=str,
                ),
            )
        try:
            async with self.session.post(
                self.url,
                json=body,
                headers=self.headers,
                params=self.query,
                timeout=self.timeout,
                allow_redirects=False,
            ) as response:
                if response.status == 429:
                    raise ModelError("MODEL_RATE_LIMITED")
                if response.status in {401, 403}:
                    raise ModelError("MODEL_ACCESS_DENIED")
                if response.status != 200:
                    raise ModelError("MODEL_REQUEST_FAILED")
                result = await response.json()
        except TimeoutError as exc:
            raise ModelError("MODEL_TIMEOUT") from exc
        except ClientConnectionError as exc:
            raise ModelError("MODEL_CONNECTION_LOST") from exc
        except (ClientError, KeyError, IndexError, ValueError, TypeError) as exc:
            if isinstance(exc, ModelError):
                raise
            raise ModelError("MODEL_UNAVAILABLE") from exc
        usage = read_usage(self.format, result.get("usage")) if isinstance(result, dict) else None
        stage = "response"
        shape = ""
        try:
            if self.format == CHAT:
                choice = result["choices"][0]
                finish = choice.get("finish_reason")
                if finish == "length":
                    shape = "finish=length"
                    raise ModelError("MODEL_INCOMPLETE")
                message = choice["message"]
                calls = message.get("tool_calls")
                content_type = type(message.get("content")).__name__
                call_count = len(calls) if isinstance(calls, list) else type(calls).__name__
                finish_label = (
                    finish if finish in ("stop", "tool_calls", "content_filter") else "other"
                )
                shape = f"finish={finish_label} content_type={content_type} tool_calls={call_count}"
                if calls:
                    stage = "tool_calls"
                    if "tools" not in body:
                        raise ModelError("MODEL_TOOLS_UNSUPPORTED")
                    return EndpointReply(None, usage, tool_calls=read_chat_calls(message))
                stage = "text"
                text = self._response(result)
                if not isinstance(text, str):
                    raise ModelError("INVALID_MODEL_OUTPUT")
                return EndpointReply(text, usage)
            if self.format == RESPONSES:
                output = result.get("output")
                items = output if isinstance(output, list) else []
                calls = [
                    item
                    for item in items
                    if isinstance(item, dict) and item.get("type") == "function_call"
                ]
                shape = (
                    f"status={result.get('status')} output={type(output).__name__} "
                    f"tool_calls={len(calls)}"
                )
                if result.get("status", "completed") != "completed":
                    raise ModelError("MODEL_INCOMPLETE")
                if calls:
                    stage = "tool_calls"
                    if "tools" not in body:
                        raise ModelError("MODEL_TOOLS_UNSUPPORTED")
                    return EndpointReply(None, usage, tool_calls=read_responses_calls(result))
            if self.format == MESSAGES and result.get("stop_reason") == "max_tokens":
                shape = "finish=max_tokens"
                raise ModelError("MODEL_INCOMPLETE")
            return EndpointReply(self._response(result), usage)
        except ModelError as exc:
            cause = f" cause={type(exc.__cause__).__name__}" if exc.__cause__ else ""
            return EndpointReply(
                None, usage, exc.code, diagnostic=f"stage={stage} {shape}{cause}".strip()
            )
        except (KeyError, IndexError, ValueError, TypeError, AttributeError) as exc:
            return EndpointReply(
                None,
                usage,
                "MODEL_UNAVAILABLE",
                diagnostic=f"stage={stage} shape={type(exc).__name__}",
            )


class OfflineModel:
    """显式的离线测试模型，验证第二轮读取已提交的上下文。"""

    def __init__(self, delay: float) -> None:
        self.delay = delay

    async def generate(self, messages: tuple[Message, ...]) -> str:
        """以确定性文本回显当前输入与上一条输入。"""
        await asyncio.sleep(self.delay)
        inputs = [message.text for message in messages if message.role == "user"]
        previous = f"。上一条是：{inputs[-2]}" if len(inputs) > 1 else ""
        return f"收到：{inputs[-1]}{previous}"


def _offline(config: dict) -> OfflineModel:
    delay = config.get("offline_delay", 0)
    if type(delay) not in (float, int) or not 0 <= delay <= 30:
        raise ConfigurationError("离线模型延迟必须在 0 到 30 秒之间")
    return OfflineModel(delay)


class ProjectModels:
    """在受管实例内共用连接池，按受信引用及修订取得模型。"""

    def __init__(self, config: dict, session: ClientSession) -> None:
        mode = config.get("model_mode", "agentconf")
        if mode not in ("offline", "agentconf"):
            raise ConfigurationError("未知 Agent 模型装配模式")
        database = config.get("agentconf_db_path")
        self._database = Path(database).expanduser() if database else None
        self._offline = _offline(config) if mode == "offline" else None
        self._session = session

    def resolve(
        self, name: str | None, expected_revision: str | None, options: ModelOptions | None = None
    ) -> tuple[TextModel, str]:
        """按目录的非秘密修订校验模型，凭证仅在工作进程内使用。"""
        if self._offline is not None:
            revision = f"offline:{self._offline.delay}"
            model = self._offline
        else:
            if not name:
                raise ConfigurationError("请为该分支选择模型端点")
            endpoint = resolve_endpoint(AgentSettings("", "", name, self._database))
            metadata = endpoint.metadata
            identity = (
                endpoint.endpoint_id,
                endpoint.revision,
                endpoint.connection.provider_id,
                endpoint.connection.provider_revision,
                endpoint.model.model_name,
                metadata.model_key if metadata else None,
                metadata.revision if metadata else None,
                metadata.base_fingerprint if metadata else None,
            )
            revision = sha256(repr(identity).encode()).hexdigest()
            model = EndpointModel(self._session, endpoint, managed=True, model_options=options)
        if expected_revision is not None and expected_revision != revision:
            raise ConfigurationError("模型端点已变更，原修订不可继续")
        return model, revision


@asynccontextmanager
async def open_model(settings: AgentSettings, config: dict) -> AsyncIterator[TextModel]:
    """由发行版选择真实端点或显式离线测试模型。"""
    mode = config.get("model_mode", "agentconf")
    if mode == "offline":
        yield _offline(config)
        return
    if mode != "agentconf":
        raise ConfigurationError("未知 Agent 模型装配模式")
    endpoint = resolve_endpoint(settings)
    async with ClientSession() as session:
        yield EndpointModel(session, endpoint)
