"""转发同源 HTTP 构件调用，并保留 Kernel 的结算结果。"""

import asyncio
import logging
from math import ceil

from ghrah_kernel.client import RemoteError
from ghrah_kernel.kernel_client import CallResult, KernelClient
from ghrah_kernel.rpc_requests import RequestError
from ghrah_kernel.wire import MessageTooLarge

from .entity.gateway import CallOutcome, ForwardError


async def _observe(
    caller: KernelClient, invocation: str, action: str, deadline: float
) -> CallResult:
    """只观察已派发的调用。清理失联不能改写原结算或掩盖取消。"""
    loop = asyncio.get_running_loop()
    try:
        async with asyncio.timeout_at(deadline):
            while (remaining := deadline - loop.time()) > 0:
                try:
                    return await caller.wait(
                        invocation, timeout_ms=min(ceil(remaining * 1000), 3000)
                    )
                except RemoteError as exc:
                    if exc.code != "WAIT_TIMEOUT":
                        raise
            raise TimeoutError
    finally:
        try:
            async with asyncio.timeout(4):
                await caller.close(invocation)
        except (RemoteError, OSError) as exc:
            logging.getLogger(__name__).warning(
                "归还调用引用失败 action=%s reason=%s",
                action,
                exc.code if isinstance(exc, RemoteError) else type(exc).__name__,
            )


async def invoke(
    caller: KernelClient, handle: str, action: str, args: dict, *, timeout_ms: int = 1500
) -> CallOutcome:
    """传递调用或抛出保留效果证据的异常。"""
    # 500 毫秒只给回执传输，不能延长 Kernel 交给提供方的执行预算。
    deadline = asyncio.get_running_loop().time() + (timeout_ms + 500) / 1000
    try:
        try:
            async with asyncio.timeout_at(deadline):
                invocation = await caller.invoke(handle, action, args, timeout_ms=timeout_ms)
        except RequestError as exc:
            await exc.abandon(caller.rpc)
            raise ForwardError(
                exc.code, "UNKNOWN" if exc.invocation_id else "NOT_DISPATCHED"
            ) from exc
        except MessageTooLarge as exc:
            raise ForwardError("TOO_LARGE", "NOT_DISPATCHED") from exc
        result = await _observe(caller, invocation, action, deadline)
    except TimeoutError as exc:
        raise ForwardError("TIMED_OUT", "UNKNOWN") from exc
    except (RemoteError, OSError) as exc:
        raise ForwardError(getattr(exc, "code", "PROVIDER_UNAVAILABLE"), "UNKNOWN") from exc
    if result.error is not None or result.delivery_status != "DELIVERED":
        code = result.error.code if result.error else result.delivery_status
        visible = code == "TOOL_NAME_CONFLICT" or (
            action == "project_agent_create"
            and code in {"CREATION_PENDING", "TEMPLATE_CONFIG_UNSUPPORTED"}
        )
        message = result.error.message if result.error and visible else None
        raise ForwardError(code, result.effect_evidence, message)
    return CallOutcome(result.value, result.effect_evidence)
