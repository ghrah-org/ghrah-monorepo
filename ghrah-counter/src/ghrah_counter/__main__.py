# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""将计数动作和本组件的 Observer 贡献注册为 Provider。"""

import asyncio
from pathlib import Path

from ghrah_kernel.context import ProviderContext
from ghrah_kernel.integration.identity import StaticIdentityConfig
from ghrah_kernel.provider import Provider, ProviderFault, ProviderResult
from ghrah_kernel.worker import connect_worker

from .store import CounterStore

SCHEMES = [
    {"name": "counter", "contract": "ghrah.counter/v1", "actions": ["read", "increment"]},
    {
        "name": "lifecycle",
        "contract": "ghrah.service-lifecycle/v1",
        "actions": ["ready", "publish"],
    },
]


async def run() -> None:
    """运行持久计数服务，按管理动作贡献前端和路由。"""
    async with connect_worker() as worker:
        config = worker.configuration
        identities = StaticIdentityConfig.from_dict(config["identities"])
        store = CounterStore(Path(config["data_dir"]))

        def open_counter(context: ProviderContext, path: str) -> dict:
            if path != "/":
                raise ProviderFault("NOT_FOUND", "未知计数资源", effect="NO_EFFECT")
            grant = identities.grant(context.principal, "system", config["service_id"])
            return {
                "result": "opened",
                "provider_object_id": "counter",
                "actions": ["read", "increment"],
                "grant": grant,
            }

        async def invoke(context: ProviderContext, action: str, _arguments: dict) -> ProviderResult:
            if action == "read":
                return ProviderResult({"value": store.read()}, "NO_EFFECT")
            if action == "increment":
                return ProviderResult({"value": store.increment()}, "EFFECT_OCCURRED")
            if context.principal != config["administrator"]:
                raise ProviderFault("ACCESS_DENIED", "需要系统管理权限", effect="NO_EFFECT")
            if action == "ready":
                return ProviderResult({"value": store.read()}, "NO_EFFECT")
            if action == "publish":
                handle = await worker.caller.open(config["observer_target"], actions=["register"])
                try:
                    await worker.caller.call(
                        handle,
                        "register",
                        {
                            "component": config["service_id"],
                            "target": config["counter_target"],
                            "node": "counter.main",
                            "module": "counter.js",
                            "routes": [
                                {"method": "GET", "path": "/api/counter", "action": "read"},
                                {
                                    "method": "POST",
                                    "path": "/api/counter/increment",
                                    "action": "increment",
                                },
                            ],
                        },
                    )
                finally:
                    await worker.caller.close(handle)
                return ProviderResult({"published": True}, "EFFECT_OCCURRED")
            raise ProviderFault("NOT_SUPPORTED", "未知计数动作", effect="NO_EFFECT")

        with store.own():
            await Provider(
                worker.endpoint,
                worker.enrollment,
                SCHEMES,
                open_handler=open_counter,
                invoke_handler=invoke,
            ).serve()


if __name__ == "__main__":
    asyncio.run(run())
