"""发布实例级模型与 MCP 配置 Scheme、浏览器路由和设置构件。"""

import asyncio
import os
from pathlib import Path

from ghrah_kernel.context import ProviderContext
from ghrah_kernel.integration.identity import StaticIdentityConfig, Subject
from ghrah_kernel.provider import Provider, ProviderFault, ProviderResult
from ghrah_kernel.worker import connect_worker

from .model_config import ACTIONS, BROWSER_ACTIONS, DIRECTORY, ModelConfig

MOUNT = "/scheme/agentconf/default"
BROWSER = "/browser"
OBSERVER = Subject("ghrah", "observer", "service").ref
SCHEMES = [
    {"name": "agentconf", "contract": "ghrah.agentconf/v1", "actions": list(ACTIONS)},
    {"name": "lifecycle", "contract": "ghrah.service-lifecycle/v1", "actions": ["publish"]},
]


async def run() -> None:
    """装配受信配置源，按句柄分离管理和只读目录。"""
    async with connect_worker() as worker:
        configuration = worker.configuration
        publish_action = "publish_ui" if "observer_publication" in configuration else "publish"
        if publish_action == "publish_ui":
            from ghrah_observer_client import publish_ui

        observer = (configuration.get("observer_publication") or {}).get("target", "observer")
        observer_principal = Subject("ghrah", observer, "service").ref
        service = configuration["service_id"]
        identities = StaticIdentityConfig.from_dict(configuration["identities"])
        database = configuration.get("agentconf_db_path")
        if database is not None and (not isinstance(database, str) or not database.strip()):
            raise ValueError("agentconf_db_path 须为非空路径")
        publish_web = configuration.get("publish_web", False)
        if type(publish_web) is not bool:
            raise ValueError("publish_web 须为布尔值")
        model = ModelConfig(Path(database).expanduser() if database else None)

        def open_resource(context: ProviderContext, path: str) -> dict:
            if provider.bound[context.scheme_id]["name"] != "agentconf" or path not in (
                "/",
                BROWSER,
            ):
                raise ProviderFault("NOT_FOUND", "模型配置资源不存在", effect="NO_EFFECT")
            if path == BROWSER and (
                not (publish_web or configuration.get("observer_publication"))
                or context.principal != observer_principal
            ):
                raise ProviderFault("ACCESS_DENIED", "浏览器入口仅供 Observer", effect="NO_EFFECT")
            try:
                grant = identities.grant(context.principal, "system", service)
            except ValueError as exc:
                raise ProviderFault(
                    "ACCESS_DENIED", "未获模型配置许可", effect="NO_EFFECT"
                ) from exc
            candidates = BROWSER_ACTIONS if path == BROWSER else ("status", DIRECTORY)
            actions = sorted(set(candidates) & set(grant["allowed_actions"]))
            if not actions:
                raise ProviderFault("ACCESS_DENIED", "未获此资源动作许可", effect="NO_EFFECT")
            return {
                "result": "opened",
                "provider_object_id": path,
                "actions": actions,
                "grant": {**grant, "allowed_actions": actions},
            }

        async def invoke(context: ProviderContext, action: str, arguments: dict) -> ProviderResult:
            if action == publish_action:
                if context.principal != configuration["administrator"]:
                    raise ProviderFault("ACCESS_DENIED", "需要系统管理权限", effect="NO_EFFECT")
                if action == "publish_ui":
                    return await publish_ui(worker.caller, configuration, arguments)
                if not publish_web:
                    return ProviderResult({"published": False}, "NO_EFFECT")
                allowed = identities.grant(observer_principal, "system", service)["allowed_actions"]
                routes = [
                    {
                        "method": "POST",
                        "path": "/api/agentconf/" + name.replace("_", "-"),
                        "action": name,
                    }
                    for name in BROWSER_ACTIONS
                    if name in allowed
                ]
                if not routes:
                    return ProviderResult({"published": False}, "NO_EFFECT")
                handle = await worker.caller.open("/observer", actions=["register"])
                try:
                    await worker.caller.call(
                        handle,
                        "register",
                        {
                            "component": service,
                            "target": MOUNT + BROWSER,
                            "node": "agentconf.connections",
                            "module": "connections.js",
                            "routes": routes,
                        },
                    )
                finally:
                    await worker.caller.close(handle)
                return ProviderResult({"published": True}, "EFFECT_OCCURRED")
            if action == "status" and context.provider_object_id == BROWSER:
                allowed = identities.grant(context.principal, "system", service)["allowed_actions"]
                actions = set(BROWSER_ACTIONS).intersection(allowed)
                initialize = bool(
                    actions & {"provider_create", "mcp_provider_create", "mcp_server_create"}
                )
                result = await asyncio.to_thread(
                    model.invoke, action, arguments, initialize=initialize
                )
                return ProviderResult(
                    {**result.value, "browser_actions": sorted(actions)}, result.reported_effect
                )
            return await asyncio.to_thread(model.invoke, action, arguments)

        provider = Provider(
            worker.endpoint,
            worker.enrollment,
            [
                {
                    **spec,
                    "actions": [
                        publish_action if action == "publish" else action
                        for action in spec["actions"]
                    ],
                }
                for spec in SCHEMES
            ],
            open_handler=open_resource,
            invoke_handler=invoke,
        )
        await provider.serve()


if __name__ == "__main__":
    os.umask(0o077)
    asyncio.run(run())
