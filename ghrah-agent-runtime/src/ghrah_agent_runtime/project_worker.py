"""受管 Project Agent 工作进程加载指定模型配置。"""

import asyncio
from contextlib import AsyncExitStack
from pathlib import Path

from ghrah.chat.actor import ModelError
from ghrah.errors import CoreError
from ghrah_kernel.context import ProviderContext
from ghrah_kernel.integration.identity import StaticIdentityConfig
from ghrah_kernel.provider import Provider, ProviderFault, ProviderResult
from ghrah_kernel.worker import connect_worker

from . import room_model_assets
from .models import open_model
from .project_model import ACTION, CONTRACT, SCHEME, generate_step
from .settings import AgentSettings, ConfigurationError
from .workspace import call_provider

SCHEMES = [
    {"name": "lifecycle", "contract": "ghrah.service-lifecycle/v1", "actions": ["ready"]},
    {"name": SCHEME, "contract": CONTRACT, "actions": [ACTION]},
]


async def run() -> None:
    """由 Init 通过独立生命周期句柄确认实例和模型已就绪。"""
    async with connect_worker() as worker, AsyncExitStack() as stack:
        config = worker.configuration
        ready = None
        model = None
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
            nonlocal ready, model
            if action == ACTION and ready is not None and model is not None:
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

                return await generate_step(model, ready, arguments, read_asset)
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
                endpoint = details["model_endpoint"]
                if config.get("model_mode", "agentconf") == "agentconf" and not endpoint:
                    raise ConfigurationError("请先为 Agent 选择模型端点")
                database = config.get("agentconf_db_path")
                settings = AgentSettings(
                    details["name"],
                    details["system_prompt"],
                    endpoint or "",
                    Path(database).expanduser() if database else None,
                )
                model = await stack.enter_async_context(open_model(settings, config))
            except (ConfigurationError, CoreError, OSError, TypeError, KeyError) as exc:
                raise ProviderFault("AGENT_STARTUP_FAILED", str(exc), effect="NO_EFFECT") from exc
            ready = {
                **arguments,
                "config_revision": details["config_revision"],
                "model_endpoint": endpoint,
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
