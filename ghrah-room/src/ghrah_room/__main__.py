"""将固定 Room 注册为 Observer 构件与 HTTP 语义投影。"""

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


async def _call_core(
    caller: KernelClient, target: str, context: ProviderContext, action: str, args: dict
) -> ProviderResult:
    try:
        handle = await caller.open(target, actions=[action])
    except RemoteError as exc:
        raise ProviderFault("PROVIDER_UNAVAILABLE", "Agent 当前不可用", effect="NO_EFFECT") from exc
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
        raise ProviderFault("PROVIDER_UNAVAILABLE", "Agent 当前不可用", effect=effect)
    if result.error is not None:
        raise ProviderFault(result.error.code, result.error.message, effect=effect)
    return ProviderResult(result.value, effect)


async def run() -> None:
    """用相同的 Core 调用适配代码运行独立的 Room 或输入框实例。"""
    async with connect_worker() as worker:
        caller = worker.caller
        config = worker.configuration
        service_id = config["service_id"]
        surface = SURFACES[config["provider"]]
        schemes = [
            {"name": surface.scheme, "contract": surface.contract, "actions": [surface.action]},
            {"name": "lifecycle", "contract": "ghrah.service-lifecycle/v1", "actions": ["publish"]},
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
            if action != "publish":
                return await _call_core(caller, "/scheme/message/default", context, action, args)
            if context.principal != config["administrator"]:
                raise ProviderFault("ACCESS_DENIED", "需要系统管理权限", effect="NO_EFFECT")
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
                                "path": "/api/room/chat",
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
