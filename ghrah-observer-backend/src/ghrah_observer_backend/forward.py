"""转发同源 HTTP 构件调用，并保留 Kernel 的结算结果。"""

import logging

from ghrah_kernel.client import RemoteError
from ghrah_kernel.kernel_client import CallResult, KernelClient
from ghrah_kernel.rpc_requests import RequestError
from ghrah_kernel.wire import MessageTooLarge

from .entity.gateway import CallOutcome, ForwardError


async def _observe(
    caller: KernelClient, invocation: str, action: str, timeout_ms: int
) -> CallResult:
    """只观察已派发的调用。清理失联不能改写原结算或掩盖取消。"""
    wait_ms = min(timeout_ms + 500, 3000)
    try:
        while True:
            try:
                return await caller.wait(invocation, timeout_ms=wait_ms)
            except RemoteError as exc:
                if exc.code != "WAIT_TIMEOUT" or timeout_ms < wait_ms:
                    raise
    finally:
        try:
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
    try:
        try:
            invocation = await caller.invoke(handle, action, args, timeout_ms=timeout_ms)
        except RequestError as exc:
            await exc.abandon(caller.rpc)
            raise ForwardError(
                exc.code, "UNKNOWN" if exc.invocation_id else "NOT_DISPATCHED"
            ) from exc
        except MessageTooLarge as exc:
            raise ForwardError("TOO_LARGE", "NOT_DISPATCHED") from exc
        result = await _observe(caller, invocation, action, timeout_ms)
    except (RemoteError, OSError) as exc:
        raise ForwardError(getattr(exc, "code", "PROVIDER_UNAVAILABLE"), "UNKNOWN") from exc
    if result.error is not None or result.delivery_status != "DELIVERED":
        code = result.error.code if result.error else result.delivery_status
        message = result.error.message if result.error and code == "TOOL_NAME_CONFLICT" else None
        raise ForwardError(code, result.effect_evidence, message)
    return CallOutcome(result.value, result.effect_evidence)
