"""Core 与受管 Project Agent 之间的模型单步契约。"""

import asyncio
from contextlib import suppress
from uuid import uuid4

from ghrah.ability.records import BoundTool
from ghrah.agents.directory import AgentRun
from ghrah.agents.model_options import ModelOptions
from ghrah.agents.model_tool_wire import (
    input_wire,
    read_calls,
    tool_definition,
)
from ghrah.agents.model_usage import MeteredReply, TokenUsage
from ghrah.agents.turn_contracts import ModelInputBudget
from ghrah.agents.turn_state import ModelInput
from ghrah.chat.actor import Message, ModelError
from ghrah.communication.records import DeliveryClaim
from ghrah_kernel.client import RemoteError
from ghrah_kernel.kernel_client import KernelClient
from ghrah_kernel.payloads import encode_payload

from .endpoint_token_budget import EndpointTokenLimits
from .model_contract import (
    ACTION,
    DEFAULT_STEP_TIMEOUT_SECONDS,
    MAX_INPUT_BYTES,
    RESULT_LEASE_SECONDS,
)
from .model_inputs import ProjectModelInputs
from .model_results import read_model_result
from .provider_calls import provider_reference
from .room_model_assets import TOKEN_BYTES, RoomModelAssets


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
        options: ModelOptions | None = None,
        model_inputs: ProjectModelInputs | None = None,
        *,
        step_timeout: float = DEFAULT_STEP_TIMEOUT_SECONDS,
    ) -> None:
        self._caller, self._path, self._domain, self._run = caller, path, domain, run
        self._assets = assets
        self._model_inputs = model_inputs
        self._mapping_windows = False
        self.supports_large_reply = False
        self._endpoint = endpoint
        self._claim = claim
        self._options = options
        self._step_timeout = step_timeout
        self._revision: str | None = None
        self._token_limits: EndpointTokenLimits | None = None
        self.supports_tool_calls = False
        self._attachments: bool | None = None
        self._vision: bool | None = None

    def for_claim(self, claim: DeliveryClaim) -> ProjectTextModel:
        """为每次迭代独立持有模型引用、修订和附件权限。"""
        configuration = claim.configuration.configuration
        return ProjectTextModel(
            self._caller,
            self._path,
            self._domain,
            self._run,
            self._assets,
            configuration.model_endpoint,
            claim,
            configuration.model_options,
            self._model_inputs,
            step_timeout=configuration.communication_timeout,
        )

    def bind_iteration(self, claim: DeliveryClaim) -> None:
        """在同一预检端口补上提交时才确定的配置节点地址。"""
        if (
            self._claim is None
            or self._claim.configuration.configuration != claim.configuration.configuration
            or self._revision != claim.endpoint_revision
        ):
            raise ModelError("MODEL_CONFIGURATION_UNAVAILABLE")
        self._claim = claim

    def for_compaction(
        self,
        endpoint: str | None,
        options: ModelOptions | None = None,
        *,
        step_timeout: float | None = None,
    ) -> ProjectTextModel:
        """以同一端点修订运行独立摘要请求。"""
        selected = options or self._options or ModelOptions()
        return self._with_options(
            endpoint,
            ModelOptions(
                context_window_tokens=selected.context_window_tokens,
                max_output_tokens=selected.max_output_tokens,
            ),
            step_timeout=self._step_timeout if step_timeout is None else step_timeout,
        )

    def for_tool_probe(self, endpoint: str | None, override: bool | None) -> ProjectTextModel:
        """使用与候选轮次一致的工具能力覆盖探测端点。"""
        return self._with_options(endpoint, ModelOptions(tools=override))

    def _with_options(
        self,
        endpoint: str | None,
        options: ModelOptions,
        *,
        step_timeout: float = DEFAULT_STEP_TIMEOUT_SECONDS,
    ) -> ProjectTextModel:
        return ProjectTextModel(
            self._caller,
            self._path,
            self._domain,
            self._run,
            self._assets,
            endpoint,
            options=options,
            model_inputs=self._model_inputs,
            step_timeout=step_timeout,
        )

    def _address(self, call_id: str) -> dict:
        address = {
            "agent_id": self._run.agent_id,
            "instance_id": self._run.instance_id,
            "call_id": call_id,
            "model_endpoint": self._endpoint,
            "endpoint_revision": self._revision,
        }
        if self._options and (options := self._options.model_dump(exclude_none=True)):
            address["model_options"] = options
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
        self._mapping_windows = result.get("input_mapping_windows") is True
        self.supports_large_reply = (
            result.get("result_mapping_windows") is True and self._caller.supports_mapping_windows
        )
        self.supports_tool_calls = tool_support
        self._attachments = result.get("supports_attachments")
        self._vision = result.get("supports_vision")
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
        token = "0" * TOKEN_BYTES if RoomModelAssets.validate(self._claim, messages) else None
        if token and self._attachments is False:
            raise ModelError("MODEL_ATTACHMENT_UNSUPPORTED")
        if self._vision is False and any(b.type == "image" for m in messages for b in m.blocks):
            raise ModelError("MODEL_IMAGE_UNSUPPORTED")
        return self._with_budget(request, token)

    def _with_budget(self, request: dict, token: str | None) -> ModelInputBudget:
        if token:
            request["attachment_token"] = token
        limit = (
            None
            if self._model_inputs is not None and self._mapping_windows and "messages" in request
            else MAX_INPUT_BYTES
        )
        if self._token_limits is not None:
            return self._token_limits.measure(request, limit)
        return ModelInputBudget(len(encode_payload(request)), limit)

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
        diagnostic = result.get("diagnostic")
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
            diagnostic if isinstance(diagnostic, str) and len(diagnostic) <= 1024 else None,
        )

    async def _exchange(self, request: dict, messages: tuple[Message, ...]) -> object:
        try:
            with self._assets.lease(self._claim, self._domain, messages) as token:
                budget = self._with_budget(request, token)
                if not budget.fits_ipc:
                    raise ModelError("MODEL_INPUT_TOO_LARGE")
                if budget.fits_model_context is False:
                    raise ModelError("MODEL_CONTEXT_BUDGET_EXCEEDED")
                async with provider_reference(self._caller, self._path, ACTION) as receipt:
                    handle = receipt["handle_id"]
                    if receipt["domain_id"] != self._domain:
                        raise ModelError("MODEL_UNAVAILABLE")
                    if (
                        self._model_inputs is not None
                        and self._mapping_windows
                        and "messages" in request
                    ):
                        with self._model_inputs.lease(
                            self._domain, request["call_id"], self._claim, encode_payload(request)
                        ) as mapping:
                            address = self._address(request["call_id"])
                            return await self._infer(handle, {**address, "input_mapping": mapping})
                    return await self._infer(handle, request)
        except TimeoutError as exc:
            raise ModelError("MODEL_TIMEOUT") from exc
        except ConnectionError as exc:
            raise ModelError("MODEL_CONNECTION_LOST") from exc
        except (RemoteError, OSError) as exc:
            raise ModelError("MODEL_UNAVAILABLE") from exc

    async def _infer(self, handle: str, request: dict) -> object:
        executing = "messages" in request or "input_mapping" in request
        seconds = self._step_timeout if executing else DEFAULT_STEP_TIMEOUT_SECONDS
        deadline = asyncio.get_running_loop().time() + seconds if seconds >= 0 else None
        mapped = self.supports_large_reply and executing
        if not mapped:
            return await self._invoke_step(handle, request, deadline)
        call_id = request["call_id"]
        try:
            receipt = await self._invoke_step(handle, {**request, "result_windows": True}, deadline)
            async with asyncio.timeout(RESULT_LEASE_SECONDS):
                return await read_model_result(self._caller, handle, call_id, receipt)
        except asyncio.CancelledError, ModelError, RemoteError, OSError:
            with suppress(RemoteError, OSError, TimeoutError):
                await self._caller.call(handle, ACTION, {"release_model_result": call_id})
            raise

    async def _invoke_step(self, handle: str, request: dict, deadline: float | None) -> object:
        started = asyncio.create_task(
            self._caller.invoke(handle, ACTION, request, deadline=deadline)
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
            # 留出 Kernel 回收调用并交付超时终态的时间。
            async with asyncio.timeout_at(deadline + 1 if deadline is not None else None):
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
