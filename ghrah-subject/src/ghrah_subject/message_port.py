"""Subject 调用 Core 消息服务的传输与效果回执。"""

from ghrah_kernel.client import RemoteError
from ghrah_kernel.context import ProviderContext
from ghrah_kernel.kernel_client import KernelClient
from ghrah_kernel.provider import ProviderFault, ProviderResult
from ghrah_kernel.rpc_requests import RequestError
from ghrah_kernel.wire import MessageTooLarge

from .entity.common import CallContext

EFFECTS = {
    "PROVIDER_REPORTED_NO_EFFECT": "NO_EFFECT",
    "PROVIDER_REPORTED_EFFECT": "EFFECT_OCCURRED",
    "NOT_DISPATCHED": "NO_EFFECT",
}


async def call_message_port(
    caller: KernelClient,
    context: ProviderContext | CallContext,
    path: str,
    action: str,
    arguments: dict,
) -> ProviderResult:
    """调用受信 Core 消息入口，传递截止时间与效果回执。"""
    try:
        handle = await caller.open(path, actions=[action])
        try:
            try:
                invocation = await caller.invoke(
                    handle, action, arguments, deadline=context.deadline
                )
            except RequestError as exc:
                await exc.abandon(caller.rpc)
                raise ProviderFault(
                    exc.code,
                    "Core 请求交付失败",
                    effect="UNKNOWN" if exc.invocation_id else "NO_EFFECT",
                ) from exc
            except MessageTooLarge as exc:
                raise ProviderFault("TOO_LARGE", "消息超过传输上限", effect="NO_EFFECT") from exc
            try:
                result = await caller.wait(invocation)
            finally:
                await caller.close(invocation)
        finally:
            await caller.close(handle)
    except (RemoteError, OSError) as exc:
        raise ProviderFault("CORE_UNAVAILABLE", "Core 消息请求结果待确认") from exc
    effect = EFFECTS.get(result.effect_evidence, "UNKNOWN")
    if result.delivery_status != "DELIVERED":
        raise ProviderFault("CORE_UNAVAILABLE", "Core 消息请求结果待确认", effect=effect)
    if result.error is not None:
        raise ProviderFault(result.error.code, result.error.message, effect=effect)
    return ProviderResult(result.value, effect)
