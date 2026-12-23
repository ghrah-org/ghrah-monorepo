"""受管 Project Agent 工作进程加载指定模型配置。"""

import asyncio
import logging
import os
from pathlib import Path

from aiohttp import ClientSession
from ghrah.legacy.agents.entity.model_options import ModelOptions
from ghrah.legacy.chat.actor import ModelError
from ghrah.legacy.errors import CoreError
from ghrah.legacy.validation import (
    identifier,
    text_value,
)
from ghrah.project_runtime import room_model_assets
from ghrah.project_runtime.model_contract import (
    ACTION,
    CONTRACT,
    CORE_AGENT_PATH,
    INPUT_ACTION,
    MAX_INPUT_BYTES,
    SCHEME,
)
from ghrah.project_runtime.provider_calls import (
    call_provider,
    provider_reference,
)
from ghrah_kernel.client import RemoteError
from ghrah_kernel.context import ProviderContext
from ghrah_kernel.integration.identity import StaticIdentityConfig
from ghrah_kernel.kernel_client import KernelClient
from ghrah_kernel.payloads import decode_payload, encode_payload
from ghrah_kernel.provider import Provider, ProviderFault, ProviderResult
from ghrah_kernel.worker import connect_worker

from .model_assets import download_asset
from .model_results import ModelResults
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
    caller: KernelClient, path: str, identity: dict, arguments: dict, mapping_windows: bool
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
        not mapping_windows
        or address.keys() & _BODY
        or not isinstance(offer, dict)
        or offer.keys() != {"token", "length"}
        or not isinstance(offer["token"], str)
        or type(offer["length"]) is not int
        or offer["length"] <= 0
    ):
        raise ProviderFault("INVALID_ARGUMENT", "模型输入映射回执无效", effect="NO_EFFECT")
    try:
        async with provider_reference(caller, path, INPUT_ACTION) as receipt:
            async with caller.map_windows(
                receipt["handle_id"],
                INPUT_ACTION,
                {"token": offer["token"], "call_id": address["call_id"]},
                capacity=offer["length"],
            ) as windows:
                payload = bytearray()
                async for window in windows:
                    end = len(payload) + len(window.data)
                    if (
                        window.version != offer["token"]
                        or end > offer["length"]
                        or window.eof != (end == offer["length"])
                    ):
                        raise ValueError("模型输入窗口版本或长度无效")
                    payload.extend(window.data)
            if len(payload) != offer["length"]:
                raise ValueError("未收到完整模型输入")
            received = decode_payload(payload)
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


def _configure_worker_logging() -> None:
    """将受管工作进程的模型请求日志追加到持久文件，避免 Windows 服务输出被丢弃。"""
    configured = os.environ.get("GHRAH_MODEL_REQUEST_LOG")
    if not configured:
        return
    target = Path(configured)
    target.parent.mkdir(parents=True, exist_ok=True)
    formatter = logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s")
    handler = logging.FileHandler(target, encoding="utf-8")
    handler.setFormatter(formatter)
    logging.basicConfig(level=logging.INFO, handlers=[handler])


async def run() -> None:
    """由 Init 确认可承接受信模型步骤的受管实例。"""
    _configure_worker_logging()
    async with (
        connect_worker(accept_shared_mapping=os.getenv("GHRAH_SHARED_MAPPING") == "1") as worker,
        ClientSession() as session,
    ):
        config = worker.configuration
        ready = None
        models = None
        identities = StaticIdentityConfig.from_dict(config["identities"])
        core_agent_path = config.get("core_agent_catalog", CORE_AGENT_PATH)
        mapping_windows = False
        result_windows = worker.caller.supports_mapping_windows
        results = ModelResults()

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

        async def _invoke(context: ProviderContext, action: str, arguments: dict) -> ProviderResult:
            nonlocal ready, models, mapping_windows
            if action == ACTION and ready is not None and models is not None:
                if context.provider_object_id != ready["instance_id"]:
                    raise ProviderFault("ACCESS_DENIED", "模型句柄不属于本实例", effect="NO_EFFECT")

                if "release_model_result" in arguments:
                    call_id = arguments["release_model_result"]
                    if arguments.keys() != {"release_model_result"} or not isinstance(call_id, str):
                        raise ProviderFault(
                            "INVALID_ARGUMENT", "归还模型结果参数无效", effect="NO_EFFECT"
                        )
                    results.release(context, call_id)
                    return ProviderResult({}, "NO_EFFECT")
                mapped = arguments.pop("result_windows", False)
                if type(mapped) is not bool or (mapped and not result_windows):
                    raise ProviderFault("NOT_SUPPORTED", "模型结果映射不可用", effect="NO_EFFECT")

                async def read_asset(token: str, attachment_id: str, offset: int) -> dict:
                    try:
                        if offset == 0 and isinstance(model, EndpointModel):
                            direct = await download_asset(worker.caller, token, attachment_id)
                            if direct is not None:
                                return direct
                        return await call_provider(
                            worker.caller,
                            room_model_assets.MOUNT,
                            room_model_assets.ACTION,
                            {"token": token, "attachment_id": attachment_id, "offset": offset},
                            timeout_ms=2500,
                        )
                    except (CoreError, RemoteError, OSError, TimeoutError) as exc:
                        raise ModelError("MODEL_ATTACHMENT_UNAVAILABLE") from exc

                arguments = await _model_input(
                    worker.caller, core_agent_path, ready, arguments, mapping_windows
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
                            "supports_attachments": callable(
                                getattr(model, "generate_with_assets", None)
                            ),
                            "supports_vision": getattr(model, "supports_vision", None),
                            "token_limits": limits.wire() if limits else None,
                            "input_mapping_windows": mapping_windows,
                            "result_mapping_windows": result_windows,
                            "supports_tool_calls": (
                                isinstance(model, EndpointModel) and model.supports_tool_calls
                            ),
                        },
                        "NO_EFFECT",
                    )
                if limits and limits.measure(arguments, None).fits_model_context is False:
                    raise ProviderFault(
                        "MODEL_CONTEXT_BUDGET_EXCEEDED",
                        "输入与输出预留超过模型窗口",
                        effect="NO_EFFECT",
                    )
                try:
                    async with asyncio.timeout_at(context.deadline):
                        result = await generate_step(
                            model, endpoint, arguments, read_asset, mapped=mapped
                        )
                except TimeoutError as exc:
                    raise ProviderFault(
                        "MODEL_TIMEOUT", "模型步骤超时", effect="NO_EFFECT"
                    ) from exc
                if mapped:
                    offer = results.offer(
                        context, arguments["call_id"], encode_payload(result.value)
                    )
                    return ProviderResult(offer, result.reported_effect)
                return result
            if context.principal != config["administrator"] or action != "ready":
                raise ProviderFault("ACCESS_DENIED", "需要 Init 生命周期权限", effect="NO_EFFECT")
            if arguments.keys() != {"project_id", "agent_id", "instance_id"} or ready is not None:
                raise ProviderFault("INVALID_ARGUMENT", "Agent 就绪请求无效", effect="NO_EFFECT")
            try:
                details = await call_provider(
                    worker.caller,
                    core_agent_path,
                    "project_agent_model",
                    {"agent_id": arguments["agent_id"]},
                    timeout_ms=2000,
                )
                models = ProjectModels(config, session)
                if worker.caller.supports_mapping_windows:
                    try:
                        async with provider_reference(worker.caller, core_agent_path, INPUT_ACTION):
                            mapping_windows = True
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

        async def invoke(context: ProviderContext, action: str, arguments: dict) -> ProviderResult:
            try:
                return await _invoke(context, action, arguments)
            except ProviderFault as exc:
                logging.getLogger(__name__).warning(
                    "模型步骤提供方失败 action=%s code=%s message=%s",
                    action,
                    exc.code,
                    str(exc),
                )
                raise
            except Exception:
                logging.getLogger(__name__).exception("模型步骤提供方异常 action=%s", action)
                raise

        provider = Provider(
            worker.endpoint,
            worker.enrollment,
            SCHEMES,
            open_handler=open_resource,
            invoke_handler=invoke,
            map_handler=results.publish,
            mapping_actions={SCHEME: [ACTION]},
        )
        await provider.serve()


if __name__ == "__main__":
    asyncio.run(run())
