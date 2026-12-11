"""受管 Project Agent 工作进程加载指定模型配置。"""

import asyncio

from aiohttp import ClientSession
from ghrah.agents.model_options import ModelOptions
from ghrah.chat.actor import ModelError
from ghrah.errors import CoreError
from ghrah.validation import identifier, text_value
from ghrah_core.project_runtime import room_model_assets
from ghrah_core.project_runtime.model_contract import (
    ACTION,
    CONTRACT,
    CORE_AGENT_PATH,
    INPUT_ACTION,
    MAX_INPUT_BYTES,
    SCHEME,
)
from ghrah_core.project_runtime.provider_calls import call_provider, provider_reference
from ghrah_kernel.client import RemoteError
from ghrah_kernel.context import ProviderContext
from ghrah_kernel.integration.identity import StaticIdentityConfig
from ghrah_kernel.kernel_client import KernelClient
from ghrah_kernel.payloads import decode_payload, encode_payload
from ghrah_kernel.provider import Provider, ProviderFault, ProviderResult
from ghrah_kernel.worker import connect_worker

from .models import EndpointModel, ProjectModels
from .project_model import generate_step
from .settings import ConfigurationError

SCHEMES = [
    {"name": "lifecycle", "contract": "ghrah.service-lifecycle/v1", "actions": ["ready"]},
    {"name": SCHEME, "contract": CONTRACT, "actions": [ACTION]},
]
_ADDRESS = {"agent_id", "instance_id", "purpose", "call_id", "model_endpoint", "endpoint_revision"}
_CLAIM = {"branch_id", "delivery_id", "turn_id", "generation", "configuration_node_id"}
_BODY = {"messages", "attachment_token", "tools"}


def _model_scope(identity: dict, arguments: dict) -> None:
    if any(arguments.get(key) != identity[key] for key in ("agent_id", "instance_id")):
        raise ProviderFault("ACCESS_DENIED", "模型步骤不属于本次 Agent 实例", effect="NO_EFFECT")
    purpose = arguments.get("purpose")
    required = _ADDRESS | _CLAIM if purpose == "dialogue" else _ADDRESS
    if (
        purpose not in ("dialogue", "compaction")
        or not required <= arguments.keys()
        or not arguments.keys() <= required | _BODY | {"model_options"}
        or (
            ({"attachment_token", "tools"} & arguments.keys())
            and (purpose != "dialogue" or "messages" not in arguments)
        )
    ):
        raise ProviderFault("INVALID_ARGUMENT", "模型步骤缺少受信领取地址", effect="NO_EFFECT")
    try:
        identifier(arguments["call_id"], "模型调用标识")
        if purpose == "dialogue":
            for key in _CLAIM - {"generation"}:
                identifier(arguments[key], "模型领取标识")
            if type(arguments["generation"]) is not int or arguments["generation"] < 1:
                raise CoreError("INVALID_ARGUMENT", "模型领取代次无效")
        for key in ("model_endpoint", "endpoint_revision"):
            if arguments[key] is not None:
                text_value(arguments[key], "模型配置引用", max_length=256)
    except CoreError as exc:
        raise ProviderFault(exc.code, str(exc), effect="NO_EFFECT") from exc


async def _model_input(
    caller: KernelClient, path: str, identity: dict, arguments: dict, mapping_capacity: int
) -> dict:
    if "input_mapping" not in arguments:
        _model_scope(identity, arguments)
        if len(encode_payload(arguments)) > MAX_INPUT_BYTES:
            raise ProviderFault("MODEL_INPUT_TOO_LARGE", "模型内联输入超出范围", effect="NO_EFFECT")
        return arguments

    address = {key: value for key, value in arguments.items() if key != "input_mapping"}
    _model_scope(identity, address)
    offer = arguments["input_mapping"]
    if (
        address.keys() & _BODY
        or not isinstance(offer, dict)
        or offer.keys() != {"token", "length"}
        or not isinstance(offer["token"], str)
        or type(offer["length"]) is not int
        or not 1 <= offer["length"] <= mapping_capacity
    ):
        raise ProviderFault("INVALID_ARGUMENT", "模型输入映射回执无效", effect="NO_EFFECT")
    try:
        async with provider_reference(caller, path, INPUT_ACTION) as receipt:
            async with caller.map_readonly(
                receipt["handle_id"],
                INPUT_ACTION,
                {"token": offer["token"], "call_id": address["call_id"]},
                capacity=offer["length"],
            ) as mapping:
                if not mapping.eof or len(mapping.data) != offer["length"]:
                    raise ValueError("只读映射未交付完整模型输入")
                received = decode_payload(bytes(mapping.data))
    except (RemoteError, OSError, TimeoutError) as exc:
        raise ProviderFault(
            "MODEL_INPUT_UNAVAILABLE", "模型输入映射不可用", effect="NO_EFFECT"
        ) from exc
    except ValueError as exc:
        raise ProviderFault("INVALID_ARGUMENT", str(exc), effect="NO_EFFECT") from exc
    if (
        not isinstance(received, dict)
        or "messages" not in received
        or {key: value for key, value in received.items() if key not in _BODY} != address
    ):
        raise ProviderFault("ACCESS_DENIED", "映射输入与受信模型步骤地址不符", effect="NO_EFFECT")
    _model_scope(identity, received)
    return received


async def run() -> None:
    """由 Init 确认可承接受信模型步骤的受管实例。"""
    async with connect_worker() as worker, ClientSession() as session:
        config = worker.configuration
        ready = None
        models = None
        identities = StaticIdentityConfig.from_dict(config["identities"])
        core_agent_path = config.get("core_agent_catalog", CORE_AGENT_PATH)
        info = await worker.caller.call(worker.caller.session["sys_handle"], "info", {})
        capacity = info.get("mapping_max_bytes")
        host_mapping_capacity = capacity if type(capacity) is int and capacity > 0 else 0
        mapping_capacity = 0

        def open_resource(context: ProviderContext, path: str) -> dict:
            if ready is None or path != "/" or provider.bound[context.scheme_id]["name"] != SCHEME:
                raise ProviderFault("NOT_FOUND", "Project Agent 模型入口不可用", effect="NO_EFFECT")
            try:
                grant = identities.grant(context.principal, "system", config["service_id"])
            except ValueError as exc:
                raise ProviderFault(
                    "ACCESS_DENIED", "模型步骤未获许可", effect="NO_EFFECT"
                ) from exc
            if ACTION not in grant["allowed_actions"]:
                raise ProviderFault("ACCESS_DENIED", "模型步骤未获许可", effect="NO_EFFECT")
            return {
                "result": "opened",
                "provider_object_id": ready["instance_id"],
                "actions": [ACTION],
                "grant": {**grant, "allowed_actions": [ACTION]},
            }

        async def invoke(context: ProviderContext, action: str, arguments: dict) -> ProviderResult:
            nonlocal ready, models, mapping_capacity
            if action == ACTION and ready is not None and models is not None:
                if context.provider_object_id != ready["instance_id"]:
                    raise ProviderFault("ACCESS_DENIED", "模型句柄不属于本实例", effect="NO_EFFECT")

                async def read_asset(token: str, attachment_id: str, offset: int) -> dict:
                    try:
                        return await call_provider(
                            worker.caller,
                            room_model_assets.MOUNT,
                            room_model_assets.ACTION,
                            {"token": token, "attachment_id": attachment_id, "offset": offset},
                            timeout_ms=2500,
                        )
                    except (CoreError, OSError) as exc:
                        raise ModelError("MODEL_ATTACHMENT_UNAVAILABLE") from exc

                arguments = await _model_input(
                    worker.caller, core_agent_path, ready, arguments, mapping_capacity
                )
                endpoint = arguments["model_endpoint"]
                try:
                    options = ModelOptions.validate_wire(arguments.get("model_options", {}))
                    model, revision = models.resolve(
                        endpoint, arguments["endpoint_revision"], options
                    )
                except CoreError as exc:
                    raise ProviderFault(exc.code, str(exc), effect="NO_EFFECT") from exc
                except ConfigurationError as exc:
                    raise ProviderFault(
                        "MODEL_CONFIGURATION_UNAVAILABLE", str(exc), effect="NO_EFFECT"
                    ) from exc
                limits = model.token_limits if isinstance(model, EndpointModel) else None
                if "messages" not in arguments:
                    return ProviderResult(
                        {
                            "revision": revision,
                            "token_limits": limits.wire() if limits else None,
                            "input_mapping_max_bytes": mapping_capacity,
                            "supports_tool_calls": (
                                isinstance(model, EndpointModel) and model.supports_tool_calls
                            ),
                        },
                        "NO_EFFECT",
                    )
                if (
                    limits
                    and limits.measure(
                        arguments, mapping_capacity or MAX_INPUT_BYTES
                    ).fits_model_context
                    is False
                ):
                    raise ProviderFault(
                        "MODEL_CONTEXT_BUDGET_EXCEEDED",
                        "输入与输出预留超过模型窗口",
                        effect="NO_EFFECT",
                    )
                return await generate_step(model, endpoint, arguments, read_asset)
            if context.principal != config["administrator"] or action != "ready":
                raise ProviderFault("ACCESS_DENIED", "需要 Init 生命周期权限", effect="NO_EFFECT")
            if arguments.keys() != {"project_id", "agent_id", "instance_id"} or ready is not None:
                raise ProviderFault("INVALID_ARGUMENT", "Agent 就绪请求无效", effect="NO_EFFECT")
            try:
                details = await call_provider(
                    worker.caller,
                    core_agent_path,
                    "project_agent_model",
                    {key: arguments[key] for key in ("project_id", "agent_id")},
                    timeout_ms=2000,
                )
                models = ProjectModels(config, session)
                if host_mapping_capacity:
                    try:
                        async with provider_reference(worker.caller, core_agent_path, INPUT_ACTION):
                            mapping_capacity = host_mapping_capacity
                    except RemoteError as exc:
                        if exc.code not in {"ACCESS_DENIED", "NOT_FOUND", "NOT_SUPPORTED"}:
                            raise
            except (ConfigurationError, CoreError, OSError, TypeError, KeyError) as exc:
                raise ProviderFault("AGENT_STARTUP_FAILED", str(exc), effect="NO_EFFECT") from exc
            ready = {
                **arguments,
                "config_revision": details["config_revision"],
                "model_endpoint": details["model_endpoint"],
            }
            return ProviderResult(ready, "EFFECT_OCCURRED")

        provider = Provider(
            worker.endpoint,
            worker.enrollment,
            SCHEMES,
            open_handler=open_resource,
            invoke_handler=invoke,
        )
        await provider.serve()


if __name__ == "__main__":
    asyncio.run(run())
