"""将 Room 和 Composer 注册为 Observer 构件与 HTTP 语义投影。"""

import asyncio
from dataclasses import dataclass

from ghrah_kernel.client import RemoteError
from ghrah_kernel.context import ProviderContext
from ghrah_kernel.integration.identity import StaticIdentityConfig
from ghrah_kernel.kernel_client import KernelClient
from ghrah_kernel.provider import Provider, ProviderFault, ProviderResult
from ghrah_kernel.worker import connect_worker


@dataclass(frozen=True, slots=True)
class Surface:
    """一个 Room 构件实例的路由、发布身份与开放插槽。"""

    scheme: str
    contract: str
    target: str
    node: str
    module: str
    method: str
    action: str
    slots: tuple[str, ...] = ()
    http_path: str = "/api/room/chat"


SURFACES = {
    "room": Surface(
        "room",
        "ghrah.room-chat/v1",
        "/room/default",
        "room.default",
        "room.js",
        "GET",
        "list",
        ("composer",),
    ),
    "room-composer": Surface(
        "composer",
        "ghrah.room-composer/v1",
        "/room/composer",
        "room.composer",
        "composer.js",
        "POST",
        "append",
    ),
}
EFFECTS = {
    "PROVIDER_REPORTED_NO_EFFECT": "NO_EFFECT",
    "PROVIDER_REPORTED_EFFECT": "EFFECT_OCCURRED",
    "NOT_DISPATCHED": "NO_EFFECT",
}


async def _forward(
    caller: KernelClient, context: ProviderContext, action: str, args: dict
) -> ProviderResult:
    try:
        handle = await caller.open("/scheme/message/default", actions=[action])
    except RemoteError as exc:
        if exc.code in {"NOT_FOUND", "ACCESS_DENIED", "INVALID_ARGUMENT"}:
            raise ProviderFault(exc.code, str(exc), effect="NO_EFFECT") from exc
        raise ProviderFault(
            "PROVIDER_UNAVAILABLE", "Room 消息服务当前不可用", effect="NO_EFFECT"
        ) from exc
    try:
        invocation = await caller.invoke(handle, action, args, deadline=context.deadline)
        try:
            result = await caller.wait(invocation)
        finally:
            await caller.close(invocation)
    finally:
        await caller.close(handle)
    effect = EFFECTS.get(result.effect_evidence, "UNKNOWN")
    if result.delivery_status != "DELIVERED":
        raise ProviderFault("PROVIDER_UNAVAILABLE", "Room 消息服务当前不可用", effect=effect)
    if result.error is not None:
        raise ProviderFault(result.error.code, result.error.message, effect=effect)
    return ProviderResult(result.value, effect)


async def run() -> None:
    """运行独立的 Room 或输入框实例，转发已经注册的同源动作。"""
    async with connect_worker() as worker:
        caller = worker.caller
        config = worker.configuration
        publish_action = "publish_ui" if "observer_publication" in config else "publish"
        service_id = config["service_id"]
        surface = SURFACES[config["provider"]]
        schemes = [
            {"name": surface.scheme, "contract": surface.contract, "actions": [surface.action]},
            {
                "name": "lifecycle",
                "contract": "ghrah.service-lifecycle/v1",
                "actions": [publish_action],
            },
        ]
        identities = StaticIdentityConfig.from_dict(config["identities"])

        def open_chat(context: ProviderContext, path: str) -> dict:
            if path != "/" or provider.bound[context.scheme_id]["name"] != surface.scheme:
                raise ProviderFault("NOT_FOUND", "Room 资源不存在", effect="NO_EFFECT")
            try:
                grant = identities.grant(context.principal, "system", service_id)
            except ValueError as exc:
                raise ProviderFault(
                    "ACCESS_DENIED", "调用者没有 Room 授权", effect="NO_EFFECT"
                ) from exc
            actions = sorted(set(grant["allowed_actions"]) & {surface.action})
            grant["allowed_actions"] = actions
            return {
                "result": "opened",
                "provider_object_id": "chat",
                "actions": actions,
                "grant": grant,
            }

        async def invoke(context: ProviderContext, action: str, args: dict) -> ProviderResult:
            if action != publish_action:
                return await _forward(caller, context, action, args)
            if context.principal != config["administrator"]:
                raise ProviderFault("ACCESS_DENIED", "需要系统管理权限", effect="NO_EFFECT")
            if action == "publish_ui":
                from ghrah_observer_backend.publication import publish_ui

                return await publish_ui(caller, config, args)
            handle = await caller.open("/observer", actions=["register"])
            try:
                await caller.call(
                    handle,
                    "register",
                    {
                        "component": service_id,
                        "target": surface.target,
                        "node": surface.node,
                        "module": surface.module,
                        "slots": list(surface.slots),
                        "routes": [
                            {
                                "method": surface.method,
                                "path": surface.http_path,
                                "action": surface.action,
                            },
                        ],
                    },
                )
            finally:
                await caller.close(handle)
            return ProviderResult({"published": True}, "EFFECT_OCCURRED")

        provider = Provider(
            worker.endpoint,
            worker.enrollment,
            schemes,
            open_handler=open_chat,
            invoke_handler=invoke,
        )
        await provider.serve()


if __name__ == "__main__":
    asyncio.run(run())
