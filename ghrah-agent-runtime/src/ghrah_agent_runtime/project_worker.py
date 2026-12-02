"""受管 Project Agent 工作进程加载指定模型配置。"""

import asyncio
from contextlib import AsyncExitStack
from pathlib import Path

from ghrah.errors import CoreError
from ghrah_kernel.context import ProviderContext
from ghrah_kernel.provider import Provider, ProviderFault, ProviderResult
from ghrah_kernel.worker import connect_worker

from .models import open_model
from .settings import AgentSettings, ConfigurationError
from .workspace import call_provider

SCHEMES = [
    {"name": "lifecycle", "contract": "ghrah.service-lifecycle/v1", "actions": ["ready"]},
]


async def run() -> None:
    """由 Init 通过独立生命周期句柄确认实例和模型已就绪。"""
    async with connect_worker() as worker, AsyncExitStack() as stack:
        config = worker.configuration
        ready = None

        def open_resource(_context: ProviderContext, _path: str) -> dict:
            raise ProviderFault(
                "ACCESS_DENIED", "Project Agent 仅通过受管入口装配", effect="NO_EFFECT"
            )

        async def invoke(context: ProviderContext, action: str, arguments: dict) -> ProviderResult:
            nonlocal ready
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
                await stack.enter_async_context(open_model(settings, config))
            except (ConfigurationError, CoreError, OSError, TypeError, KeyError) as exc:
                raise ProviderFault("AGENT_STARTUP_FAILED", str(exc), effect="NO_EFFECT") from exc
            ready = {
                **arguments,
                "config_revision": details["config_revision"],
                "model_endpoint": endpoint,
            }
            return ProviderResult(ready, "EFFECT_OCCURRED")

        await Provider(
            worker.endpoint,
            worker.enrollment,
            SCHEMES,
            open_handler=open_resource,
            invoke_handler=invoke,
        ).serve()


if __name__ == "__main__":
    asyncio.run(run())
