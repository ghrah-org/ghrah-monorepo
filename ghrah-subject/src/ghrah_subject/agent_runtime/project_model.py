"""Core 与受管 Project Agent 之间的模型单步契约。"""

import asyncio
from contextlib import suppress
from dataclasses import asdict
from uuid import uuid4

from ghrah.ability.records import BoundTool
from ghrah.agents.directory import AgentRun
from ghrah.agents.model_tool_wire import (
    call_wire,
    input_wire,
    read_calls,
    read_inputs,
    read_tools,
    tool_definition,
)
from ghrah.agents.model_usage import MeteredReply, TokenUsage
from ghrah.agents.turn_contracts import ModelInputBudget
from ghrah.agents.turn_state import ModelInput
from ghrah.chat.actor import MAX_REPLY_BYTES, Message, ModelError, TextModel
from ghrah.communication.records import DeliveryClaim
from ghrah.errors import CoreError
from ghrah.validation import encoded_size
from ghrah_kernel.client import RemoteError
from ghrah_kernel.kernel_client import KernelClient
from ghrah_kernel.payloads import encode_payload
from ghrah_kernel.provider import ProviderFault, ProviderResult

from .endpoint_token_budget import EndpointTokenLimits
from .model_assets import ReadBlock
from .models import EndpointModel
from .room_model_assets import TOKEN_BYTES, RoomModelAssets

SCHEME = "project-agent-model"
CONTRACT = "ghrah.project-agent-model/v1"
ACTION = "step"
MAX_INPUT_BYTES = 56 * 1024
TIMEOUT_MS = 65_000


class ProjectTextModel:
    """把 Core 选中的模型步骤发给已接纳的确切进程域。"""

    supports_conversation = True
    managed_tool_calls = True

    def __init__(
        self,
        caller: KernelClient,
        path: str,
        domain: str,
        run: AgentRun,
        assets: RoomModelAssets,
        endpoint: str | None,
        claim: DeliveryClaim | None = None,
    ) -> None:
        self._caller, self._path, self._domain, self._run = caller, path, domain, run
        self._assets = assets
        self._endpoint = endpoint
        self._claim = claim
        self._revision: str | None = None
        self._token_limits: EndpointTokenLimits | None = None
        self.supports_tool_calls = False

    def for_claim(self, claim: DeliveryClaim) -> ProjectTextModel:
        """为每次领取独立持有模型引用、修订和附件权限。"""
        return ProjectTextModel(
            self._caller,
            self._path,
            self._domain,
            self._run,
            self._assets,
            claim.configuration.configuration.model_endpoint,
            claim,
        )

    def for_compaction(self, endpoint: str | None) -> ProjectTextModel:
        """以同一端点修订运行独立摘要请求。"""
        return ProjectTextModel(
            self._caller, self._path, self._domain, self._run, self._assets, endpoint
        )

    def _address(self, call_id: str) -> dict:
        address = {
            "agent_id": self._run.agent_id,
            "instance_id": self._run.instance_id,
            "call_id": call_id,
            "model_endpoint": self._endpoint,
            "endpoint_revision": self._revision,
        }
        if self._claim is None:
            return {**address, "purpose": "compaction"}
        turn = self._claim.turn
        return {
            **address,
            "purpose": "dialogue",
            "branch_id": turn.delivery.branch_id,
            "delivery_id": turn.delivery.delivery_id,
            "turn_id": turn.turn_id,
            "generation": turn.delivery.execution_generation,
            "configuration_node_id": self._claim.configuration.source_node_id,
        }

    async def prepare(self, expected_revision: str | None) -> str:
        """在推理前确认端点修订，续跑继续使用原修订。"""
        self._revision = expected_revision
        result = await self._exchange(self._address(uuid4().hex), ())
        revision = result.get("revision") if isinstance(result, dict) else None
        tool_support = result.get("supports_tool_calls") if isinstance(result, dict) else None
        if (
            not isinstance(revision, str)
            or not revision
            or type(tool_support) is not bool
            or (expected_revision is not None and revision != expected_revision)
        ):
            raise ModelError("MODEL_CONFIGURATION_UNAVAILABLE")
        self._revision = revision
        self._token_limits = EndpointTokenLimits.from_wire(result.get("token_limits"))
        self.supports_tool_calls = tool_support
        return revision

    async def step(
        self, inputs: tuple[ModelInput, ...], tools: tuple[BoundTool, ...]
    ) -> MeteredReply:
        """通过受信 Provider 执行独占的兼容压缩步骤。"""
        return await self.step_for_turn(inputs, tools, uuid4().hex)

    def _request(
        self,
        inputs: tuple[ModelInput, ...],
        tools: tuple[BoundTool, ...],
        call_id: str,
    ) -> dict:
        request = {**self._address(call_id), "messages": [input_wire(item) for item in inputs]}
        if tools:
            request["tools"] = [tool_definition(tool) for tool in tools]
        return request

    def measure_input(
        self, inputs: tuple[ModelInput, ...], tools: tuple[BoundTool, ...], call_id: str
    ) -> ModelInputBudget:
        """按实际端口编码计量，附件占位符与真实租约令牌等长。"""
        request = self._request(inputs, tools, call_id)
        messages = tuple(item for item in inputs if isinstance(item, Message))
        token = "0" * TOKEN_BYTES if RoomModelAssets.addresses(messages) else None
        return self._with_budget(request, token)

    def _with_budget(self, request: dict, token: str | None) -> ModelInputBudget:
        if token:
            request["attachment_token"] = token
        if self._token_limits is not None:
            return self._token_limits.measure(request, MAX_INPUT_BYTES)
        return ModelInputBudget(len(encode_payload(request)), MAX_INPUT_BYTES)

    async def step_for_turn(
        self, inputs: tuple[ModelInput, ...], tools: tuple[BoundTool, ...], call_id: str
    ) -> MeteredReply:
        """以 Core 固定的领取、模型修订和调用编号执行推理。"""
        messages = tuple(item for item in inputs if isinstance(item, Message))
        if (tools or len(messages) != len(inputs)) and (
            self._claim is None
            or not self._claim.turn.delivery.exclusive
            or not self.supports_tool_calls
        ):
            raise ModelError("MODEL_TOOLS_UNSUPPORTED")
        result = await self._exchange(self._request(inputs, tools, call_id), messages)
        if not isinstance(result, dict):
            raise ModelError("INVALID_MODEL_OUTPUT")
        text, error = result.get("text"), result.get("error")
        calls = read_calls(result.get("tool_calls", [])) if error is None else ()
        if error is not None:
            text = None
        elif not calls and not isinstance(text, str):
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
            calls,
        )

    async def _exchange(self, request: dict, messages: tuple[Message, ...]) -> object:
        try:
            with self._assets.lease(self._claim, self._domain, messages) as token:
                budget = self._with_budget(request, token)
                if not budget.fits_ipc:
                    raise ModelError("MODEL_INPUT_TOO_LARGE")
                if budget.fits_model_context is False:
                    raise ModelError("MODEL_CONTEXT_BUDGET_EXCEEDED")
                opened = asyncio.create_task(
                    self._caller.open_receipt(self._path, actions=[ACTION])
                )
                try:
                    receipt = await asyncio.shield(opened)
                except asyncio.CancelledError:
                    with suppress(RemoteError, OSError, TimeoutError):
                        await self._caller.close((await opened)["handle_id"])
                    raise
                handle = receipt["handle_id"]
                try:
                    if receipt["domain_id"] != self._domain:
                        raise ModelError("MODEL_UNAVAILABLE")
                    return await self._infer(handle, request)
                finally:
                    with suppress(RemoteError, OSError):
                        await self._caller.close(handle)
        except TimeoutError as exc:
            raise ModelError("MODEL_TIMEOUT") from exc
        except (RemoteError, OSError) as exc:
            raise ModelError("MODEL_UNAVAILABLE") from exc

    async def _infer(self, handle: str, request: dict) -> object:
        started = asyncio.create_task(
            self._caller.invoke(handle, ACTION, request, timeout_ms=TIMEOUT_MS)
        )
        try:
            invocation = await asyncio.shield(started)
        except asyncio.CancelledError:
            with suppress(RemoteError, OSError, TimeoutError):
                invocation = await started
                await self._cancel(invocation)
                await self._caller.close(invocation)
            raise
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
            await self._cancel(invocation)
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

    async def _cancel(self, invocation: str) -> None:
        with suppress(RemoteError, OSError, TimeoutError):
            await self._caller.cancel(invocation)


async def generate_step(
    model: TextModel,
    endpoint: str | None,
    arguments: dict,
    read_asset: ReadBlock,
) -> ProviderResult:
    """在已验证的领取范围内执行单次模型调用。"""
    if len(encode_payload(arguments)) > MAX_INPUT_BYTES:
        raise ProviderFault("INVALID_ARGUMENT", "模型步骤输入超出范围", effect="NO_EFFECT")
    try:
        inputs = read_inputs(arguments["messages"])
        tools = read_tools(arguments.get("tools", []))
    except (CoreError, ModelError) as exc:
        raise ProviderFault("INVALID_ARGUMENT", "模型步骤输入格式无效", effect="NO_EFFECT") from exc
    messages = tuple(item for item in inputs if isinstance(item, Message))
    structured = bool(tools) or len(messages) != len(inputs)
    if structured and arguments["purpose"] != "dialogue":
        raise ProviderFault("INVALID_ARGUMENT", "当前模型步骤不允许工具", effect="NO_EFFECT")
    calls = ()
    usage = None
    model_name = model.model if isinstance(model, EndpointModel) else None
    try:
        token = arguments.get("attachment_token")
        if structured:
            if not isinstance(model, EndpointModel):
                raise ModelError("MODEL_TOOLS_UNSUPPORTED")
            received = await model.generate_tool_step(inputs, tools, token, read_asset)
            result, usage, error, calls = (
                received.text,
                received.usage,
                received.error,
                received.tool_calls,
            )
        elif isinstance(model, EndpointModel):
            received = await model.generate_measured(messages, token, read_asset)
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
    if error is None and not calls:
        error = _reply_error(result)
    reply = {
        "text": result if error is None else None,
        "error": error,
        "endpoint": endpoint or None,
        "model": model_name,
        "usage": asdict(usage) if usage is not None else None,
    }
    if calls:
        reply["tool_calls"] = [call_wire(call) for call in calls]
        if len(encode_payload(reply)) > MAX_INPUT_BYTES:
            del reply["tool_calls"]
            reply["error"] = "REPLY_TOO_LARGE"
    return ProviderResult(reply, "NO_EFFECT")


def _reply_error(result: object) -> str | None:
    if not isinstance(result, str):
        return "INVALID_MODEL_OUTPUT"
    try:
        size = encoded_size(result)
    except UnicodeError:
        return "INVALID_REPLY"
    return "REPLY_TOO_LARGE" if size > MAX_REPLY_BYTES else None
