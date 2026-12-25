# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""Kernel Provider 入口：把 ``ghrah.evolution/v1`` 声明的动作接到路由表。"""

from __future__ import annotations

import asyncio
from typing import Any

from ghrah_kernel.provider import Provider, ProviderFault, ProviderResult
from ghrah_kernel.worker import connect_worker

from ghrah_evolution.actions import Action
from ghrah_evolution.facades import HANDLERS
from ghrah_evolution.routing import Dispatcher, build_routes
from ghrah_evolution.service import EvolutionConfig, EvolutionService
from ghrah_evolution.worker import EvolutionWorker

__all__ = ["SCHEMES", "main"]

SCHEMES: tuple[dict[str, Any], ...] = (
    {
        "name": "evolution",
        "contract": "ghrah.evolution/v1",
        "actions": [action.value for action in Action],
    },
    {
        "name": "lifecycle",
        "contract": "ghrah.service-lifecycle/v1",
        "actions": ["publish_ui"],
    },
)


async def main() -> None:
    """接管内核连接，按声明的动作服务请求。"""
    async with connect_worker(requires_ns_root=True) as worker:
        config = EvolutionConfig.from_mapping(worker.configuration)
        service = EvolutionService(config, caller=worker.caller)
        dispatcher = Dispatcher(service, build_routes(HANDLERS))

        def open_resource(context: Any, path: str) -> dict[str, Any]:
            spec = provider.bound[context.scheme_id]
            if path != "/":
                raise ProviderFault("NOT_FOUND", "Evolution 资源不存在", effect="NO_EFFECT")
            return {
                "result": "opened",
                "provider_object_id": spec["name"],
                "actions": list(spec["actions"]),
            }

        async def invoke(context: Any, action: str, arguments: Any) -> ProviderResult:
            try:
                value, effect = await dispatcher.dispatch(action, arguments)
            except ValueError as exc:
                raise ProviderFault("INVALID_ARGUMENT", str(exc), effect="NO_EFFECT") from exc
            return ProviderResult(value, effect)

        provider = Provider(
            worker.endpoint,
            worker.enrollment,
            SCHEMES,
            open_handler=open_resource,
            invoke_handler=invoke,
        )
        executor = EvolutionWorker(service)
        executor.start()
        try:
            await provider.serve()
        finally:
            await executor.stop()


def run() -> None:
    """同步入口，供受管服务的 ``python -m`` 调用。"""
    asyncio.run(main())


if __name__ == "__main__":
    run()
