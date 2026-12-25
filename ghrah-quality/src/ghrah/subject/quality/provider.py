# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""Kernel Provider 入口：把 ``ghrah.quality/v1`` 声明的动作接到路由表。"""

from __future__ import annotations

import asyncio
from typing import Any

from ghrah.subject.quality.actions import Action
from ghrah.subject.quality.config import QualityHttpConfig
from ghrah.subject.quality.errors import QualityCheckError
from ghrah.subject.quality.facades import HANDLERS, QualityRuntime
from ghrah.subject.quality.routing import Dispatcher, build_routes
from ghrah.subject.quality.service import QualityCheckService, QualityCheckSettings
from ghrah_kernel.provider import Provider, ProviderFault, ProviderResult
from ghrah_kernel.worker import connect_worker

__all__ = ["SCHEMES", "main"]

SCHEMES: tuple[dict[str, Any], ...] = (
    {
        "name": "quality",
        "contract": "ghrah.quality/v1",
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
    async with connect_worker(requires_ns_root=False) as worker:
        config = QualityHttpConfig.from_env()
        service = QualityCheckService(
            settings=QualityCheckSettings(
                default_model_endpoint=config.model_endpoint,
                agentconf_db_path=config.agentconf_db_path,
                max_attempts=config.max_attempts,
            )
        )
        dispatcher = Dispatcher(QualityRuntime(config, service), build_routes(HANDLERS))

        def open_resource(context: Any, path: str) -> dict[str, Any]:
            spec = provider.bound[context.scheme_id]
            if path != "/":
                raise ProviderFault("NOT_FOUND", "Quality 资源不存在", effect="NO_EFFECT")
            return {
                "result": "opened",
                "provider_object_id": spec["name"],
                "actions": list(spec["actions"]),
            }

        async def invoke(context: Any, action: str, arguments: Any) -> ProviderResult:
            try:
                value, effect = await dispatcher.dispatch(action, arguments)
            except QualityCheckError as exc:
                raise ProviderFault(exc.code, str(exc), effect="NO_EFFECT") from exc
            except ValueError as exc:
                raise ProviderFault("invalid_request", str(exc), effect="NO_EFFECT") from exc
            return ProviderResult(value, effect)

        provider = Provider(
            worker.endpoint,
            worker.enrollment,
            SCHEMES,
            open_handler=open_resource,
            invoke_handler=invoke,
        )
        try:
            await provider.serve()
        finally:
            await service.aclose()


def run() -> None:
    """同步入口，供受管服务的 ``python -m`` 调用。"""
    asyncio.run(main())


if __name__ == "__main__":
    run()
