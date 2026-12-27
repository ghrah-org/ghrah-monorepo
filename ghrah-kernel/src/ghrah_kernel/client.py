# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""高层消息客户端；call 是 SDK 帮助函数，不代表完整 ABI。"""

import asyncio
from dataclasses import dataclass
from typing import Any

from .endpoint import Endpoint
from .payloads import decode_payload, encode_payload
from .protocol import Envelope, ErrorRecord, ProtocolError, decode_envelope
from .rpc_payload import encode_inline

PROVIDER_SLOTS = 16


@dataclass(frozen=True)
class CallResult:
    invocation_id: str
    settlement_state: str
    dispatch_fact: str
    effect_evidence: str
    value: Any
    error: ErrorRecord | None
    delivery_status: str = "DELIVERED"
    policy_action_required: bool = False

    @classmethod
    def from_reply(cls, invocation: str, reply: Envelope) -> CallResult:
        """保留同一调用的结算、派发与效果证据。"""
        meta = reply.meta
        error = ErrorRecord(**meta["call_error"]) if meta["call_error"] else None
        return cls(
            invocation,
            meta["settlement_state"],
            meta["dispatch_fact"],
            meta["effect_evidence"],
            wait_value(reply),
            error,
            meta["delivery_status"],
            meta["policy_action_required"],
        )


@dataclass(frozen=True)
class ReadResult:
    data: bytes
    eof: bool


def wait_value(reply: Envelope) -> Any:
    """解码等待结果，保留调用已结算但正文未能交付的证据。"""
    if reply.opaque_payload is None:
        return None
    try:
        return decode_payload(reply.opaque_payload)
    except (ValueError, RecursionError, MemoryError) as exc:
        if "invocation_id" not in reply.meta:
            raise
        reply.meta["delivery_status"] = (
            "MAPPING_RESOURCE_EXHAUSTED" if isinstance(exc, MemoryError) else "PROTOCOL_ERROR"
        )
        return None


class RemoteError(RuntimeError):
    """远端拒绝或调用失败。已取得调用回执时，保留派发与效果证据。"""

    def __init__(self, error: ErrorRecord, *, receipt: CallResult | None = None):
        self.code = error.code
        self.receipt = receipt
        super().__init__(error.message)


class InvokeRejectedError(RemoteError):
    """Kernel 在 invoke 入口明确拒绝，尚未交给动作执行器。"""

    # 只有直接来自入口的已知拒绝才能排除派发。内部错误和未知错误保留对账责任。
    codes = frozenset(
        {
            "ACCESS_DENIED",
            "WAIT_CYCLE",
            "INVALID_DEPENDENCY",
            "DEPENDENCY_BUSY",
            "EXPIRED",
            "INVALID_ARGUMENT",
            "INVALID_HANDLE",
            "NOT_SUPPORTED",
            "PROVIDER_UNAVAILABLE",
            "QUOTA_EXCEEDED",
            "REVOKED",
            "SESSION_REQUIRED",
            "SHUTTING_DOWN",
            "STALE_REFERENCE",
        }
    )


class RpcClient:
    def __init__(self, endpoint: Endpoint):
        self.endpoint = endpoint
        self._next_id = 0
        self._pending: dict[int, asyncio.Future[Envelope]] = {}
        self._reclaims: set[asyncio.Task[None]] = set()
        self._reader: asyncio.Task | None = None
        self._failure: BaseException | None = None
        self._slots = asyncio.Semaphore(PROVIDER_SLOTS)
        self.event_handler = None
        self.failure_handler = None

    async def call(self, action: str, arguments: Any, *, timeout: float = 2) -> Any:
        reply = await self.exchange({"action": action}, encode_payload(arguments), timeout=timeout)
        if reply.error is not None:
            raise RemoteError(reply.error)
        return decode_payload(reply.opaque_payload)

    async def exchange(
        self,
        meta: dict,
        opaque_payload: bytes | None = None,
        *,
        timeout: float | None = 2,
        prepare=None,
        downstream: int | None = None,
        creates_invocation: bool = False,
    ) -> Envelope:
        """通用控制信封往返；此层不解读业务 bytes。"""
        async with self._slots:
            return await self._exchange(
                meta,
                opaque_payload,
                timeout=timeout,
                prepare=prepare,
                downstream=downstream,
                creates_invocation=creates_invocation,
            )

    async def _exchange(
        self,
        meta: dict,
        opaque_payload: bytes | None = None,
        *,
        timeout: float | None = 2,
        prepare=None,
        sent=None,
        downstream: int | None = None,
        creates_invocation: bool = False,
    ) -> Envelope:
        """已取得连接名额。所有请求共用编号、写入与回复清理。"""
        if self._failure is not None:
            raise ConnectionError("客户端连接不可用") from self._failure
        if self._reader is None:
            self._reader = asyncio.create_task(self._read_responses())
        self._next_id += 1
        req_id = self._next_id
        request = Envelope("request", req_id, meta, opaque_payload)
        response = asyncio.get_running_loop().create_future()
        self._pending[req_id] = response
        submitted = False
        transferred = False
        try:
            data = encode_inline(request, self.endpoint.max_bytes, downstream)

            def commit():
                nonlocal submitted
                if creates_invocation and response.cancelled():
                    raise ConnectionError("请求已在提交前取消")
                if prepare is not None:
                    prepare(request)
                submitted = True
                return data

            async with asyncio.timeout(timeout):
                await self.endpoint.send(b"", prepare=commit)
                if sent is not None:
                    sent()
                return await asyncio.shield(response) if creates_invocation else await response
        except asyncio.CancelledError, TimeoutError:
            if creates_invocation and submitted:
                # 帧已交给发送端。保留原请求编号，迟到回复只负责释放观察权。
                transferred = True
                response.add_done_callback(lambda done: self._reclaim(req_id, done))
            raise
        except (EOFError, OSError) as exc:
            raise ConnectionError("消息连接已结束") from exc
        finally:
            if not transferred:
                self._pending.pop(req_id, None)
                if not response.done():
                    response.cancel()
                elif not response.cancelled():
                    response.exception()

    def _reclaim(self, req_id: int, response: asyncio.Future[Envelope]) -> None:
        self._pending.pop(req_id, None)
        if response.cancelled() or response.exception() is not None:
            return
        reply = response.result()
        reference = reply.meta.get("invocation_id")
        if self._failure or reply.error or not isinstance(reference, str):
            return
        task = asyncio.create_task(self._close_observation(reference))
        self._reclaims.add(task)
        task.add_done_callback(self._reclaims.discard)

    async def _close_observation(self, reference: str) -> None:
        # close 只放弃观察，不取消执行。断连时由 Kernel 收回整个会话。
        for _ in range(2):
            try:
                async with asyncio.timeout(4):
                    reply = await self.exchange({"op": "close", "reference": reference})
                    if not reply.error or reply.error.code == "INVALID_HANDLE":
                        return
            except TimeoutError:
                continue
            except OSError, ProtocolError:
                return

    async def _read_responses(self) -> None:
        try:
            while True:
                reply = decode_envelope(await self.endpoint.receive())
                if reply.kind == "event" and self.event_handler is not None:
                    self.event_handler(reply)
                    continue
                if reply.kind != "response":
                    raise ProtocolError("客户端只接收 response")
                pending = self._pending.get(reply.req_id)
                if pending is not None and not pending.done():
                    pending.set_result(reply)
        except (EOFError, OSError, ConnectionError, ProtocolError) as exc:
            self._failure = exc
            if self.failure_handler is not None:
                self.failure_handler()
            for pending in self._pending.values():
                if not pending.done():
                    pending.set_exception(ConnectionError("消息连接已结束"))

    async def aclose(self) -> None:
        self._failure = ConnectionError("客户端已关闭")
        await self.endpoint.aclose()
        if self._reader is not None:
            await self._reader
        if self._reclaims:
            await asyncio.gather(*self._reclaims, return_exceptions=True)

    async def __aenter__(self) -> RpcClient:
        return self

    async def __aexit__(self, *args: Any) -> None:
        await self.aclose()
