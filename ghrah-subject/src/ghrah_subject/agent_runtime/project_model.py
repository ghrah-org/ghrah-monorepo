"""Core 与受管 Project Agent 之间的文本模型单步契约。"""

import asyncio
from contextlib import suppress
from dataclasses import asdict
from uuid import uuid4

from ghrah.ability.records import BoundTool
from ghrah.agents.directory import AgentRun
from ghrah.agents.model_usage import MeteredReply, TokenUsage
from ghrah.agents.turn_executor import ModelInput
from ghrah.chat.actor import MAX_REPLY_BYTES, Message, ModelError, TextModel
from ghrah.chat.content import content_blocks
from ghrah.errors import CoreError
from ghrah.validation import encoded_size
from ghrah_kernel.client import RemoteError
from ghrah_kernel.kernel_client import KernelClient
from ghrah_kernel.payloads import encode_payload
from ghrah_kernel.provider import ProviderFault, ProviderResult

from .model_assets import ReadBlock
from .models import EndpointModel
from .room_model_assets import RoomModelAssets

SCHEME = "project-agent-model"
CONTRACT = "ghrah.project-agent-model/v1"
ACTION = "step"
MAX_INPUT_BYTES = 56 * 1024
TIMEOUT_MS = 65_000


class ProjectTextModel:
    """把 Core 选中的文本步骤发给已接纳的确切进程域。"""

    supports_conversation = True

    def __init__(
        self, caller: KernelClient, path: str, domain: str, run: AgentRun, assets: RoomModelAssets
    ) -> None:
        self._caller, self._path, self._domain, self._run = caller, path, domain, run
        self._assets = assets

    async def step(
        self, inputs: tuple[ModelInput, ...], tools: tuple[BoundTool, ...]
    ) -> MeteredReply:
        """通过受信 Provider 执行纯文本推理。"""
        if tools or any(not isinstance(item, Message) for item in inputs):
            raise ModelError("MODEL_TOOLS_UNSUPPORTED")
        request = {
            "agent_id": self._run.agent_id,
            "instance_id": self._run.instance_id,
            "messages": [
                {
                    "role": item.role,
                    "text": item.text,
                    **({"blocks": [block.wire() for block in item.blocks]} if item.blocks else {}),
                }
                for item in inputs
                if isinstance(item, Message)
            ],
        }
        if len(encode_payload(request)) > MAX_INPUT_BYTES:
            raise ModelError("MODEL_INPUT_TOO_LARGE")
        call_id = uuid4().hex
        try:
            receipt = await self._caller.open_receipt(self._path, actions=[ACTION])
            handle = receipt["handle_id"]
            try:
                if receipt["domain_id"] != self._domain:
                    raise ModelError("MODEL_UNAVAILABLE")
                with self._assets.lease(
                    self._run,
                    self._domain,
                    tuple(item for item in inputs if isinstance(item, Message)),
                ) as token:
                    if token:
                        request["attachment_token"] = token
                    result = await self._infer(handle, request)
            finally:
                with suppress(RemoteError, OSError):
                    await self._caller.close(handle)
        except TimeoutError as exc:
            raise ModelError("MODEL_TIMEOUT") from exc
        except (RemoteError, OSError) as exc:
            raise ModelError("MODEL_UNAVAILABLE") from exc
        if not isinstance(result, dict):
            raise ModelError("INVALID_MODEL_OUTPUT")
        text, error = result.get("text"), result.get("error")
        if error is not None:
            text = None
        elif not isinstance(text, str):
            error, text = "INVALID_MODEL_OUTPUT", None
        endpoint, model_name = result.get("endpoint"), result.get("model")
        return MeteredReply(
            call_id,
            endpoint if isinstance(endpoint, str) and len(endpoint) <= 128 else None,
            model_name if isinstance(model_name, str) and len(model_name) <= 256 else None,
            text,
            error
            if isinstance(error, str)
            else "INVALID_MODEL_OUTPUT"
            if error is not None
            else None,
            TokenUsage.from_wire(result.get("usage")),
        )

    async def _infer(self, handle: str, request: dict) -> object:
        invocation = await self._caller.invoke(handle, ACTION, request, timeout_ms=TIMEOUT_MS)
        try:
            async with asyncio.timeout(TIMEOUT_MS / 1000 + 1):
                while True:
                    try:
                        reply = await self._caller.wait(invocation, timeout_ms=2000)
                        break
                    except RemoteError as exc:
                        if exc.code != "WAIT_TIMEOUT":
                            raise
        except TimeoutError, asyncio.CancelledError:
            with suppress(RemoteError, OSError):
                await self._caller.cancel(invocation)
            raise
        finally:
            with suppress(RemoteError, OSError):
                await self._caller.close(invocation)
        if reply.settlement_state == "TIMED_OUT":
            raise ModelError("MODEL_TIMEOUT")
        if reply.error is not None:
            code = reply.error.code
            if code.startswith("MODEL_") or code in {"INVALID_REPLY", "REPLY_TOO_LARGE"}:
                raise ModelError(code)
            raise ModelError("MODEL_UNAVAILABLE")
        if reply.delivery_status != "DELIVERED":
            raise ModelError("MODEL_UNAVAILABLE")
        return reply.value


async def generate_step(
    model: TextModel,
    identity: dict,
    arguments: dict,
    read_asset: ReadBlock,
) -> ProviderResult:
    """工作进程校验固定实例和文本输入，再调用已打开的模型。"""
    if (
        not isinstance(arguments, dict)
        or not {"agent_id", "instance_id", "messages"} <= arguments.keys()
        or not arguments.keys() <= {"agent_id", "instance_id", "messages", "attachment_token"}
        or any(arguments[key] != identity[key] for key in ("agent_id", "instance_id"))
    ):
        raise ProviderFault("ACCESS_DENIED", "模型调用不属于本次 Agent 实例", effect="NO_EFFECT")
    raw = arguments["messages"]
    if not isinstance(raw, list) or not raw or len(encode_payload(arguments)) > MAX_INPUT_BYTES:
        raise ProviderFault("INVALID_ARGUMENT", "模型步骤输入超出范围", effect="NO_EFFECT")
    messages = []
    for item in raw:
        if (
            not isinstance(item, dict)
            or not {"role", "text"} <= item.keys()
            or not item.keys() <= {"role", "text", "blocks"}
            or item["role"] not in ("system", "user", "assistant")
            or not isinstance(item["text"], str)
        ):
            raise ProviderFault("INVALID_ARGUMENT", "模型消息格式无效", effect="NO_EFFECT")
        try:
            blocks = content_blocks(item.get("blocks", []))
        except CoreError as exc:
            raise ProviderFault(exc.code, str(exc), effect="NO_EFFECT") from exc
        if blocks and item["role"] != "user":
            raise ProviderFault("INVALID_ARGUMENT", "附件只属于用户消息", effect="NO_EFFECT")
        messages.append(Message(item["role"], item["text"], blocks))
    usage = None
    model_name = model.model if isinstance(model, EndpointModel) else None
    try:
        token = arguments.get("attachment_token")
        if isinstance(model, EndpointModel):
            received = await model.generate_measured(
                tuple(messages), token if isinstance(token, str) else None, read_asset
            )
            result, usage, error = received.text, received.usage, received.error
        elif any(message.blocks for message in messages):
            generate_with_assets = getattr(model, "generate_with_assets", None)
            if generate_with_assets is None or not isinstance(token, str):
                raise ModelError("MODEL_ATTACHMENT_UNSUPPORTED")
            result, error = await generate_with_assets(tuple(messages), token, read_asset), None
        else:
            result, error = await model.generate(tuple(messages)), None
    except ModelError as exc:
        raise ProviderFault(exc.code, "模型执行失败", effect="NO_EFFECT") from exc
    if error is None:
        error = _reply_error(result)
    return ProviderResult(
        {
            "text": result if error is None else None,
            "error": error,
            "endpoint": identity.get("model_endpoint") or None,
            "model": model_name,
            "usage": asdict(usage) if usage is not None else None,
        },
        "NO_EFFECT",
    )


def _reply_error(result: object) -> str | None:
    if not isinstance(result, str):
        return "INVALID_MODEL_OUTPUT"
    try:
        size = encoded_size(result)
    except UnicodeError:
        return "INVALID_REPLY"
    return "REPLY_TOO_LARGE" if size > MAX_REPLY_BYTES else None
