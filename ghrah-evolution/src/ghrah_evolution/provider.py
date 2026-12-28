# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""Kernel Provider 传输适配器：把 ``ghrah.evolution/v1`` 动作接到共享分派器。"""

from __future__ import annotations

import asyncio
from typing import Any

from ghrah_kernel.provider import Provider, ProviderFault, ProviderResult
from ghrah_kernel.worker import connect_worker

from ghrah_evolution.bootstrap import EvolutionRuntime, build_runtime
from ghrah_evolution.routing import SCHEMES, Action, CallContext, encode_outcome
from ghrah_evolution.service.config import EvolutionConfig

__all__ = ["SCHEMES", "invoke", "main", "open_resource"]


def open_resource(provider: Provider, context: Any, path: str) -> dict[str, Any]:
    """打开内核声明的资源；演化方案只暴露根资源。"""
    spec = provider.bound[context.scheme_id]
    if path != "/":
        raise ProviderFault("NOT_FOUND", "Evolution 资源不存在", effect="NO_EFFECT")
    return {
        "result": "opened",
        "provider_object_id": spec["name"],
        "actions": list(spec["actions"]),
    }


async def invoke(
    runtime: EvolutionRuntime, context: Any, action: str, arguments: Any
) -> ProviderResult:
    """经共享分派器执行一个内核动作，并把参数错误映射为 ProviderFault。"""
    try:
        call_context = CallContext(
            channel="provider",
            principal=str(getattr(context, "principal", "") or "") or None,
        )
        outcome = await runtime.dispatcher.dispatch(action, call_context, arguments)
        wire, effect = encode_outcome(Action(action), outcome)
    except ValueError as exc:
        raise ProviderFault("INVALID_ARGUMENT", str(exc), effect="NO_EFFECT") from exc
    return ProviderResult(wire, effect)


async def main() -> None:
    """接管内核连接，经唯一装配根构造运行时并按声明动作服务请求。"""
    async with connect_worker(requires_ns_root=True) as worker:
        config = EvolutionConfig.from_mapping(worker.configuration)
        runtime = build_runtime(config, caller=worker.caller)
        provider = Provider(
            worker.endpoint,
            worker.enrollment,
            SCHEMES,
            open_handler=lambda context, path: open_resource(provider, context, path),
            invoke_handler=lambda context, action, arguments: invoke(
                runtime, context, action, arguments
            ),
        )
        runtime.start()
        try:
            await provider.serve()
        finally:
            await runtime.aclose()


def run() -> None:
    """同步入口，供受管服务的 ``python -m`` 调用。"""
    asyncio.run(main())


if __name__ == "__main__":
    run()
