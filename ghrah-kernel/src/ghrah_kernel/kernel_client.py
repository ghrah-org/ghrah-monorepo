# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""机制入口的高层客户端，业务 codec 仍只在 SDK 使用。"""

import asyncio
import os
import secrets
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
from typing import Any

from .channel_endpoint import DataEndpoint
from .client import RemoteError, RpcClient
from .direct_download import TRANSPORT, receive_direct_download
from .payloads import decode_payload, encode_payload
from .protocol import ErrorRecord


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


@dataclass(frozen=True)
class ReadResult:
    data: bytes
    eof: bool


class KernelClient:
    def __init__(self, rpc: RpcClient):
        self.rpc = rpc
        self.session: dict = {}
        self.shutdown_report = None

    async def _request(self, op: str, *, payload: bytes | None = None, **parameters):
        reply = await self.rpc.exchange({"op": op, **parameters}, payload, timeout=4)
        if reply.error is not None:
            raise RemoteError(reply.error)
        return reply

    async def hello(
        self,
        credential: str,
        *,
        requires_ns_root: bool = True,
        accept_transfers: bool = False,
        accept_channels: bool = False,
    ) -> dict:
        self.session = (
            await self._request(
                "hello",
                credential=credential,
                requires_ns_root=requires_ns_root,
                accept_transfers=accept_transfers,
                accept_channels=accept_channels,
            )
        ).meta
        return self.session

    async def register(self, domain: str, schemes: list[dict], key: str) -> dict:
        return (
            await self._request("register", domain=domain, schemes=schemes, registration_key=key)
        ).meta

    async def open(self, path: str, *, base: str | None = None, actions=None) -> str:
        return (await self.open_receipt(path, base=base, actions=actions))["handle_id"]

    async def open_receipt(self, path: str, *, base: str | None = None, actions=None) -> dict:
        """打开资源，返回句柄及其精确实例标识。"""
        return (
            await self._request(
                "open", base=base or self.session.get("ns_root_handle"), path=path, actions=actions
            )
        ).meta

    async def dup(self, handle: str, **constraints) -> dict:
        return (await self._request("dup", handle=handle, **constraints)).meta

    async def revoke(self, selector: dict) -> dict:
        return (await self._request("revoke", selector=selector)).meta

    async def cancel(self, invocation: str) -> dict:
        return (await self._request("cancel", invocation=invocation)).meta

    async def wait_event(self, *, timeout_ms=2000) -> dict:
        return (
            await self._request(
                "wait", system_events=self.session["system_events"], timeout_ms=timeout_ms
            )
        ).meta["event"]

    async def subscribe(self, handle, topic="events", *, cursor=None) -> str:
        return (await self._request("subscribe", handle=handle, topic=topic, cursor=cursor)).meta[
            "handle_id"
        ]

    async def wait_any(self, targets: list[dict], *, timeout_ms=2000) -> dict:
        reply = await self._request("wait", targets=targets, timeout_ms=timeout_ms)
        return {
            **reply.meta,
            "value": decode_payload(reply.opaque_payload)
            if reply.opaque_payload is not None
            else None,
        }

    async def wait_item(self, handle, *, kind="subscription", timeout_ms=2000) -> dict:
        return await self.wait_any([{"kind": kind, "reference": handle}], timeout_ms=timeout_ms)

    async def create_timer(self, milliseconds) -> str:
        return (
            await self.call(
                self.session["time_handle"], "create_timer", {"milliseconds": milliseconds}
            )
        )["handle_id"]

    async def cancel_timer(self, handle) -> dict:
        return await self.call(self.session["time_handle"], "cancel_timer", {"handle": handle})

    async def channel(
        self,
        handle: str,
        *,
        direction: str = "upload",
        quota: int | None = None,
        transport: str | None = None,
        action: str | None = None,
        parameters: dict | None = None,
    ) -> dict:
        """申请通道。指定独立传输时，先确认内核支持该传输方式。"""
        options = {"quota": quota if quota is not None else 4096}
        if transport is not None:
            if quota is not None:
                raise RemoteError(ErrorRecord("INVALID_ARGUMENT", "独立下载通道不接受中转容量"))
            info = await self.call(self.session["sys_handle"], "info", {})
            if transport not in info.get("channel_transports", []):
                raise RemoteError(ErrorRecord("NOT_SUPPORTED", "内核未公布此通道传输方式"))
            options = {"transport": transport}
            if action is not None:
                options["action"] = action
            if parameters is not None:
                options["parameters"] = parameters
        return (await self._request("channel", handle=handle, direction=direction, **options)).meta

    async def receive_channel(self, receipt: dict) -> DataEndpoint:
        """在接收会话上领取原请求授予的端点，并一并接管其引用。"""
        if receipt.get("transport") != TRANSPORT:
            raise ValueError("回执不是可直传的通道")
        reference = receipt["handle_id"]
        claim = await self._request(
            "channel",
            handle=reference,
            claim=receipt["channel_id"],
            channel_request_id=receipt["channel_request_id"],
            nonce=secrets.token_hex(32),
        )
        try:
            endpoint = await receive_direct_download(claim.meta["data_offer"])
        except BaseException:
            with suppress(RemoteError, OSError, TimeoutError):
                await self.close(reference)
            raise
        return DataEndpoint(self, reference, endpoint)

    @asynccontextmanager
    async def download(
        self, path: str, action: str, parameters: dict
    ) -> AsyncIterator[tuple[dict, DataEndpoint]]:
        """以暂用资源引用申请并领取下载，退出时完整收尾。"""
        handle = await self.open(path, actions=[action])
        cancelled = False
        try:
            receipt = await self.channel(
                handle,
                direction="download",
                transport=TRANSPORT,
                action=action,
                parameters=parameters,
            )
            async with await self.receive_channel(receipt) as endpoint:
                yield receipt["data_metadata"], endpoint
        except asyncio.CancelledError, TimeoutError:
            cancelled = True
            raise
        finally:

            async def finish():
                if cancelled:
                    # 回执可能尚未到达，撤回源引用可清除在途端点。
                    with suppress(RemoteError, OSError, TimeoutError):
                        await self.revoke({"type": "handle", "handle": handle})
                with suppress(RemoteError, OSError, TimeoutError):
                    await self.close(handle)

            await asyncio.shield(asyncio.create_task(finish()))

    async def read(self, handle, max_bytes=16384, *, timeout_ms=2000) -> ReadResult:
        reply = await self._request(
            "read",
            handle=handle,
            max_bytes=max_bytes,
            deadline=time.monotonic() + timeout_ms / 1000,
        )
        return ReadResult(reply.opaque_payload, reply.meta["eof"])

    async def write(self, handle, data: bytes, *, timeout_ms=2000) -> int:
        if not isinstance(data, bytes):
            raise TypeError("write 需要 bytes")
        return (
            await self._request(
                "write", handle=handle, payload=data, deadline=time.monotonic() + timeout_ms / 1000
            )
        ).meta["accepted_bytes"]

    async def invoke(
        self,
        handle: str,
        action: str,
        arguments: Any,
        *,
        deadline: float | None = None,
        timeout_ms: int | None = None,
    ) -> str:
        if timeout_ms is not None:
            if deadline is not None:
                raise ValueError("deadline 与 timeout_ms 二选一")
            deadline = time.monotonic() + timeout_ms / 1000
        return (
            await self._request(
                "invoke",
                handle=handle,
                action=action,
                payload=encode_payload(arguments),
                deadline=deadline,
            )
        ).meta["invocation_id"]

    async def wait(self, invocation: str, *, timeout_ms: int = 2000) -> CallResult:
        reply = await self._request("wait", invocation=invocation, timeout_ms=timeout_ms)
        meta = reply.meta
        error = ErrorRecord(**meta["call_error"]) if meta["call_error"] else None
        return CallResult(
            invocation,
            meta["settlement_state"],
            meta["dispatch_fact"],
            meta["effect_evidence"],
            decode_payload(reply.opaque_payload) if reply.opaque_payload is not None else None,
            error,
            meta["delivery_status"],
            meta["policy_action_required"],
        )

    async def close(self, reference: str) -> dict:
        return (await self._request("close", reference=reference)).meta

    async def call(self, handle: str, action: str, arguments: Any) -> Any:
        """组合 invoke/wait/close，不增加基础入口。"""
        invocation = await self.invoke(handle, action, arguments)
        try:
            if os.name == "nt" and action == "spawn" and handle == self.session.get("proc_handle"):
                # 较慢的受管操作沿用同一次调用。单个 wait 的 ABI 预算仍为 3 秒。
                async with asyncio.timeout(11):
                    while True:
                        try:
                            result = await self.wait(invocation, timeout_ms=3000)
                            break
                        except RemoteError as exc:
                            if exc.code != "WAIT_TIMEOUT":
                                raise
            else:
                result = await self.wait(invocation)
            if result.error is not None:
                raise RemoteError(result.error)
            if result.delivery_status != "DELIVERED":
                raise RemoteError(ErrorRecord(result.delivery_status, "结果交付资格已失效"))
            return result.value
        finally:
            await self.close(invocation)

    async def spawn(
        self, service_key: str, kind: str, *, spawn_key: str, fixture="normal", entry_key=None
    ) -> dict:
        return await self.call(
            self.session["proc_handle"],
            "spawn",
            {
                "service_key": service_key,
                "kind": kind,
                "spawn_key": spawn_key,
                "fixture": fixture,
                "entry_key": entry_key,
            },
        )

    async def kill(self, domain: str) -> dict:
        return await self.call(self.session["proc_handle"], "kill", {"domain": domain})

    async def status(self, domain: str) -> dict:
        return await self.call(self.session["proc_handle"], "status", {"domain": domain})

    async def process_snapshot(self) -> dict:
        return await self.call(self.session["proc_handle"], "snapshot", {})

    async def wait_domain(self, domain, *, timeout_ms=200) -> dict:
        return await self.call(
            self.session["proc_handle"], "wait", {"domain": domain, "timeout_ms": timeout_ms}
        )

    async def drain(self, domain, *, timeout_ms=50) -> dict:
        return await self.call(
            self.session["proc_handle"], "drain", {"domain": domain, "timeout_ms": timeout_ms}
        )

    async def ack_policy(self, record, decision) -> dict:
        return await self.call(
            self.session["proc_handle"],
            "ack_policy",
            {
                "invocation_id": record["invocation_id"],
                "domain_id": record["domain_id"],
                "decision": decision,
            },
        )

    async def wait_supervision(self, *, timeout_ms=200) -> dict:
        return (
            await self.wait_any(
                [{"kind": "supervision", "reference": self.session["supervision_events"]}],
                timeout_ms=timeout_ms,
            )
        )["event"]

    async def stats(self) -> dict:
        return await self.call(self.session["sys_handle"], "stats", {})

    async def shutdown(self, *, mode="drain", drain_timeout_ms=500, domain_order=None) -> dict:
        reply = await self.rpc.exchange(
            {
                "op": "shutdown",
                "admin_cap": self.session.get("proc_handle"),
                "mode": mode,
                "drain_timeout_ms": drain_timeout_ms,
                "domain_order": domain_order or [],
            },
            timeout=None,
        )
        if reply.error:
            raise RemoteError(reply.error)
        self.shutdown_report = reply.meta
        return reply.meta

    async def aclose(self) -> None:
        await self.rpc.aclose()
