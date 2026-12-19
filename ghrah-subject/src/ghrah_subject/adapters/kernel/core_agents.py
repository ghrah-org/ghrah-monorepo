"""只向受信 Core 目录派发原创建载荷，保留交付与结算证据。"""

from collections.abc import Callable
from contextlib import suppress

from ghrah_kernel.client import RemoteError
from ghrah_kernel.kernel_client import KernelClient
from ghrah_kernel.rpc_requests import RequestError
from ghrah_kernel.wire import MessageTooLarge

from ...entity.common import CallContext
from ...entity.creation import CoreReceipt, CreationError, Effect, Intent
from ...routing.template_models import encode

_ACTION = "agent_create"
_EFFECTS: dict[str, Effect] = {
    "PROVIDER_REPORTED_EFFECT": "EFFECT_OCCURRED",
    "PROVIDER_REPORTED_NO_EFFECT": "NO_EFFECT",
    "NOT_DISPATCHED": "NO_EFFECT",
}


class KernelCoreAgents:
    def __init__(self, caller: KernelClient, target: str) -> None:
        self._caller = caller
        self._target = target

    async def create(
        self, ctx: CallContext, intent: Intent, before_send: Callable[[], None]
    ) -> CoreReceipt:
        """打开句柄后复查归档，关闭失败也不能覆盖已取得的回执。"""
        effect: Effect = "NO_EFFECT"
        try:
            handle = await self._caller.open(self._target, actions=[_ACTION])
            try:
                before_send()
                effect = "UNKNOWN"
                invocation = await self._caller.invoke(
                    handle, _ACTION, encode(intent.payload), deadline=ctx.deadline
                )
                try:
                    result = await self._caller.wait(invocation)
                finally:
                    with suppress(RemoteError, OSError):
                        await self._caller.close(invocation)
            finally:
                with suppress(RemoteError, OSError):
                    await self._caller.close(handle)
        except RequestError as exc:
            await exc.abandon(self._caller.rpc)
            if not exc.invocation_id:
                raise CreationError(exc.code, "创建请求未交付", "NO_EFFECT") from exc
            raise CreationError("CREATION_PENDING", "创建结果待确认", "UNKNOWN") from exc
        except MessageTooLarge as exc:
            raise CreationError("MESSAGE_TOO_LARGE", "创建请求过大", "NO_EFFECT") from exc
        except (RemoteError, OSError) as exc:
            if isinstance(exc, RemoteError) and exc.receipt:
                effect = _EFFECTS.get(exc.receipt.effect_evidence, "UNKNOWN")
            raise CreationError(
                "CREATION_PENDING", "创建结果待确认，请用同一请求重试", effect
            ) from exc
        effect = _EFFECTS.get(result.effect_evidence, "UNKNOWN")
        if result.delivery_status != "DELIVERED":
            raise CreationError("CREATION_PENDING", "创建回执未送达", effect)
        if result.error is not None:
            if effect == "NO_EFFECT":
                raise CreationError(result.error.code, result.error.message, effect)
            raise CreationError("CREATION_PENDING", "创建结果待确认", effect)
        value = result.value
        if (
            not isinstance(value, dict)
            or value.get("request_id") != intent.payload.request_id
            or not isinstance(value.get("agent_id"), str)
        ):
            raise CreationError("CREATION_PENDING", "创建回执待核对", effect)
        return CoreReceipt(value["request_id"], value["agent_id"], effect)
