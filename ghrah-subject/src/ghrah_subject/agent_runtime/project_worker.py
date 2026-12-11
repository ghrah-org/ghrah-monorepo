"""受管 Project Agent 工作进程加载指定模型配置。"""

import asyncio

from aiohttp import ClientSession
from ghrah.agents.model_options import ModelOptions
from ghrah.chat.actor import ModelError
from ghrah.errors import CoreError
from ghrah.validation import identifier, text_value
from ghrah_core.project_runtime import room_model_assets
from ghrah_core.project_runtime.model_contract import ACTION, CONTRACT, MAX_INPUT_BYTES, SCHEME
from ghrah_core.project_runtime.provider_calls import call_provider
from ghrah_kernel.client import RemoteError
from ghrah_kernel.context import ProviderContext
from ghrah_kernel.integration.identity import StaticIdentityConfig
from ghrah_kernel.payloads import encode_payload
from ghrah_kernel.provider import Provider, ProviderFault, ProviderResult
from ghrah_kernel.worker import connect_worker

from .model_assets import download_asset
from .models import EndpointModel, ProjectModels
from .project_model import generate_step
from .settings import ConfigurationError

SCHEMES = [
    {"name": "lifecycle", "contract": "ghrah.service-lifecycle/v1", "actions": ["ready"]},
    {"name": SCHEME, "contract": CONTRACT, "actions": [ACTION]},
]
_ADDRESS = {"agent_id", "instance_id", "purpose", "call_id", "model_endpoint", "endpoint_revision"}
_CLAIM = {"branch_id", "delivery_id", "turn_id", "generation", "configuration_node_id"}


def _model_scope(identity: dict, arguments: dict) -> None:
    if any(arguments.get(key) != identity[key] for key in ("agent_id", "instance_id")):
        raise ProviderFault("ACCESS_DENIED", "模型步骤不属于本次 Agent 实例", effect="NO_EFFECT")
    purpose = arguments.get("purpose")
    required = _ADDRESS | _CLAIM if purpose == "dialogue" else _ADDRESS
    if (
        purpose not in ("dialogue", "compaction")
        or not required <= arguments.keys()
        or not arguments.keys()
        <= required | {"messages", "attachment_token", "tools", "model_options"}
        or (
            ({"attachment_token", "tools"} & arguments.keys())
            and (purpose != "dialogue" or "messages" not in arguments)
        )
        or len(encode_payload(arguments)) > MAX_INPUT_BYTES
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


async def run() -> None:
    """由 Init 确认可承接受信模型步骤的受管实例。"""
    async with connect_worker() as worker, ClientSession() as session:
        config = worker.configuration
        ready = None
        models = None
        identities = StaticIdentityConfig.from_dict(config["identities"])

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
            nonlocal ready, models
            if action == ACTION and ready is not None and models is not None:
                if context.provider_object_id != ready["instance_id"]:
                    raise ProviderFault("ACCESS_DENIED", "模型句柄不属于本实例", effect="NO_EFFECT")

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

                _model_scope(ready, arguments)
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
                            "supports_tool_calls": (
                                isinstance(model, EndpointModel) and model.supports_tool_calls
                            ),
                        },
                        "NO_EFFECT",
                    )
                if (
                    limits
                    and limits.measure(arguments, MAX_INPUT_BYTES).fits_model_context is False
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
                    config.get("core_agent_catalog", "/scheme/agent/project"),
                    "project_agent_model",
                    {key: arguments[key] for key in ("project_id", "agent_id")},
                    timeout_ms=2000,
                )
                models = ProjectModels(config, session)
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
