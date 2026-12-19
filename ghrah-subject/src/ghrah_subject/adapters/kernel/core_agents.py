"""只向受信 Core 目录派发原创建载荷，保留交付与结算证据。"""

import re
from collections.abc import Callable
from contextlib import suppress

from ghrah_kernel.client import RemoteError
from ghrah_kernel.kernel_client import KernelClient, closing_reference
from ghrah_kernel.rpc_requests import RequestError
from ghrah_kernel.wire import MessageTooLarge

from ...entity.common import CallContext, SubjectError
from ...entity.creation import CommittedCreation, CoreReceipt, CreationError, Effect, Intent
from ...routing.template_models import encode

_ACTION = "agent_create"
_LOOKUP = "agent_creation_get"


def _lookup_error(code: str) -> SubjectError:
    if code in {"UNKNOWN_ACTION", "NOT_SUPPORTED"}:
        return SubjectError("LOOKUP_UNSUPPORTED", "当前 Core 不支持创建查证")
    if code in {"REVOKED", "ACCESS_DENIED"}:
        return SubjectError("LOOKUP_DENIED", "创建查证未获许可")
    if code == "STORAGE_UNAVAILABLE":
        return SubjectError("LOOKUP_STORAGE", "Core 回执存储暂不可用")
    return SubjectError("LOOKUP_UNAVAILABLE", "创建查证暂不可用")


def _decode_lookup(value: object, request_id: str) -> CommittedCreation | None:
    if isinstance(value, dict) and value.get("request_id") == request_id:
        if value == {"request_id": request_id, "state": "absent"}:
            return None
        if (
            value.keys() == {"request_id", "state", "agent_id", "retirement_state"}
            and value["state"] == "committed"
            and isinstance(value["agent_id"], str)
            and re.fullmatch(r"[0-9a-f]{32}", value["agent_id"])
            and value["retirement_state"] in ("live", "retiring", "retired")
        ):
            return CommittedCreation(request_id, value["agent_id"], value["retirement_state"])
    raise SubjectError("LOOKUP_INVALID", "创建查证回执与原请求不符")


_EFFECTS: dict[str, Effect] = {
    "PROVIDER_REPORTED_EFFECT": "EFFECT_OCCURRED",
    "PROVIDER_REPORTED_NO_EFFECT": "NO_EFFECT",
    "NOT_DISPATCHED": "NO_EFFECT",
}


class KernelCoreAgents:
    def __init__(self, caller: KernelClient, target: str) -> None:
        self._caller = caller
        self._target = target

    async def lookup_creation(self, request_id: str) -> CommittedCreation | None:
        """只请求查证动作，核对交付、效果、原键和精确响应形状。"""
        try:
            handle = await self._caller.open(self._target, actions=[_LOOKUP])
            async with closing_reference(self._caller, handle):
                invocation = await self._caller.invoke(
                    handle, _LOOKUP, {"request_id": request_id}, timeout_ms=2000
                )
                async with closing_reference(self._caller, invocation):
                    result = await self._caller.wait(invocation)
        except RequestError as exc:
            await exc.abandon(self._caller.rpc)
            raise _lookup_error(exc.code) from exc
        except RemoteError as exc:
            raise _lookup_error(exc.code) from exc
        except OSError as exc:
            raise _lookup_error("IO") from exc
        if result.error:
            raise _lookup_error(result.error.code)
        if result.delivery_status != "DELIVERED" or result.settlement_state != "COMPLETED":
            raise _lookup_error("DELIVERY")
        if (
            result.invocation_id != invocation
            or result.dispatch_fact != "DISPATCHED"
            or result.effect_evidence != "PROVIDER_REPORTED_NO_EFFECT"
        ):
            raise SubjectError("LOOKUP_INVALID", "创建查证的调用或效果证据无效")
        return _decode_lookup(result.value, request_id)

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
