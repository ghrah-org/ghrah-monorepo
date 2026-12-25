"""Core 运行时对受信服务执行有界查询。"""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress

from ghrah.legacy.errors import CoreError
from ghrah_kernel.client import RemoteError
from ghrah_kernel.kernel_client import KernelClient


@asynccontextmanager
async def provider_reference(caller: KernelClient, path: str, action: str) -> AsyncIterator[dict]:
    """持有确切的服务引用，取消与迟到的打开回执竞争时仍关闭句柄。"""
    opened = asyncio.create_task(caller.open_receipt(path, actions=[action]))
    try:
        receipt = await asyncio.shield(opened)
    except asyncio.CancelledError:
        with suppress(RemoteError, OSError, TimeoutError):
            await caller.close((await opened)["handle_id"])
        raise
    try:
        yield receipt
    finally:
        with suppress(RemoteError, OSError, TimeoutError):
            await caller.close(receipt["handle_id"])


async def call_provider(
    caller: KernelClient,
    path: str,
    action: str,
    payload: dict,
    *,
    timeout_ms: int,
) -> dict:
    """调用有界的受信端口，按 Kernel 等待预算读取结果。"""
    try:
        handle = await caller.open(path, actions=[action])
        try:
            invocation = await caller.invoke(handle, action, payload, timeout_ms=timeout_ms)
            try:
                async with asyncio.timeout(timeout_ms / 1000 + 2):
                    while True:
                        try:
                            reply = await caller.wait(invocation, timeout_ms=min(timeout_ms, 3000))
                            break
                        except RemoteError as exc:
                            if exc.code != "WAIT_TIMEOUT":
                                raise
            except TimeoutError, asyncio.CancelledError:
                with suppress(RemoteError, OSError):
                    await caller.cancel(invocation)
                raise
            finally:
                await caller.close(invocation)
        finally:
            await caller.close(handle)
    except RemoteError as exc:
        raise CoreError("PROVIDER_UNAVAILABLE", f"受信服务不可用（{exc.code}：{exc}）") from exc
    except (OSError, TimeoutError) as exc:
        raise CoreError(
            "PROVIDER_UNAVAILABLE", f"受信服务不可用（{type(exc).__name__}：{exc}）"
        ) from exc
    if reply.error is not None:
        raise CoreError(reply.error.code, reply.error.message)
    if reply.delivery_status != "DELIVERED" or not isinstance(reply.value, dict):
        raise CoreError("PROVIDER_UNAVAILABLE", "受信服务返回结果不可用")
    return reply.value
