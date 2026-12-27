# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""机制入口的高层客户端，业务 codec 仍只在 SDK 使用。"""

import asyncio
import os
import time
from collections.abc import AsyncIterator
from contextlib import AbstractAsyncContextManager, asynccontextmanager, suppress
from typing import Any
from uuid import uuid4

from . import channel_endpoint
from .channel_endpoint import DataEndpoint
from .client import CallResult as CallResult
from .client import InvokeRejectedError, RemoteError, RpcClient, wait_value
from .client import ReadResult as ReadResult
from .dependency import DEPENDENCY, synchronous
from .mapping import MAX_MAPPING_BYTES, ReadOnlyMapping, receive_mapping
from .mapping_contract import MAPPING_VERSION, SHARED_MAPPING, offer
from .payloads import encode_payload
from .process_reconciliation import EXIT_ACK
from .process_snapshot import read_snapshot
from .protocol import ErrorRecord
from .rpc_payload import (
    REFERENCE,
    REQUESTS,
    RESULTS,
    RPC_PAYLOAD,
    accepted_selection,
    declaration,
    directions,
    reference_error,
    request_limits,
)
from .rpc_requests import mapped_limits, needs_mapping, submit
from .rpc_results import ResultReader
from .snapshot_contract import SNAPSHOT_PAGES


@asynccontextmanager
async def closing_reference(caller: KernelClient, reference: str) -> AsyncIterator[None]:
    """归还引用。失联时保留原异常及其结算证据。"""
    try:
        yield
    except BaseException:
        with suppress(RemoteError, OSError):
            await caller.close(reference)
        raise
    else:
        await caller.close(reference)


class KernelClient:
    def __init__(self, rpc: RpcClient):
        self.rpc = rpc
        self.session: dict = {}
        self.shutdown_report = None
        self._results = ResultReader()
        self._mapping_requests = asyncio.Semaphore(8)
        self._budgets: dict[str, tuple[dict, dict]] = {}

    async def _request(self, op: str, *, payload: bytes | None = None, **parameters):
        options = {"creates_invocation": True} if op == "invoke" else {}
        if op == "invoke" and self._budgets:
            actions, mapped = self._budgets.get(parameters.get("handle"), ({}, {}))
            action = parameters.get("action")
            if needs_mapping(self.rpc, parameters, payload, mapped):
                return await submit(self.rpc, self.session[RPC_PAYLOAD], parameters, payload)
            limit = actions.get(action)
            if limit is not None:
                options["downstream"] = limit
        reply = await self.rpc.exchange({"op": op, **parameters}, payload, timeout=4, **options)
        if reply.error is not None:
            if op == "invoke" and reply.error.code in InvokeRejectedError.codes:
                if reply.error.code in {"INVALID_HANDLE", "REVOKED", "STALE_REFERENCE", "EXPIRED"}:
                    self._budgets.pop(parameters.get("handle"), None)
                raise InvokeRejectedError(reply.error)
            raise RemoteError(reply.error)
        if op == "wait" and REFERENCE in reply.meta:
            selected = self.session.get(RPC_PAYLOAD, {})
            code = reference_error(
                reply,
                "result",
                allowed="result" in selected.get("mapped_directions", ()),
                generation=selected.get("admission_generation"),
            )
            if code:
                raise RemoteError(ErrorRecord(code, "等待回执包含未获准的正文引用"))
            invocation = reply.meta.get("invocation_id")
            if "targets" in parameters:
                target = {"kind": "invocation", "reference": invocation}
                valid = reply.meta.get("target") == target and target in parameters["targets"]
            else:
                valid = invocation == parameters.get("invocation")
            if not valid:
                raise RemoteError(ErrorRecord("PROTOCOL_ERROR", "结果与等待目标不一致"))
            reply = await self._results.receive(self.rpc, self._mapping_requests, reply)
        if op == "close":
            self._budgets.pop(parameters["reference"], None)
        if RPC_PAYLOAD in self.session:
            receipt = None
            if op in ("open", "dup"):
                receipt = reply.meta
            elif op == "wait" and (
                parameters.get("system_events")
                or reply.meta.get("target", {}).get("kind") == "system"
            ):
                receipt = reply.meta.get("event")
            if isinstance(receipt, dict) and isinstance(receipt.get("handle_id"), str):
                limits = request_limits(self.session[RPC_PAYLOAD], receipt)
                if limits:
                    self._budgets[receipt["handle_id"]] = (
                        limits,
                        mapped_limits(self.rpc, receipt, limits),
                    )
        return reply

    async def hello(
        self,
        credential: str,
        *,
        requires_ns_root: bool = True,
        accept_transfers: bool = False,
        accept_channels: bool = False,
        accept_shared_mapping: bool = False,
        rpc_payload_directions: tuple[str, ...] = (),
        accept_snapshot_pages: bool = True,
        accept_exit_ack: bool = False,
    ) -> dict:
        extension = {SHARED_MAPPING: offer("reader")} if accept_shared_mapping else {}
        extension[DEPENDENCY] = True
        if accept_snapshot_pages:
            extension[SNAPSHOT_PAGES] = True
        if accept_exit_ack:
            extension[EXIT_ACK] = True
        if accept_shared_mapping and "result" in rpc_payload_directions:
            extension[RESULTS] = True
        if accept_shared_mapping and "request" in rpc_payload_directions:
            extension[REQUESTS] = True
        if rpc_payload_directions:
            extension[RPC_PAYLOAD] = declaration(
                "caller", directions=directions(list(rpc_payload_directions))
            )
        self.session = (
            await self._request(
                "hello",
                credential=credential,
                requires_ns_root=requires_ns_root,
                accept_transfers=accept_transfers,
                accept_channels=accept_channels,
                **extension,
            )
        ).meta
        self.exit_ack_enabled = (
            accept_exit_ack and "proc_handle" in self.session and self.session.get(EXIT_ACK) is True
        )
        selected = self.session.get(RPC_PAYLOAD)
        if not accepted_selection(
            selected,
            rpc_payload_directions,
            reader=self.session.get(SHARED_MAPPING),
            allow_results=RESULTS in extension,
            allow_requests=REQUESTS in extension,
        ):
            self.session.pop(RPC_PAYLOAD, None)
        self._budgets.clear()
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
        value = wait_value(reply)
        return {**reply.meta, "value": value}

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
        return await channel_endpoint.channel(
            self,
            handle,
            direction=direction,
            quota=quota,
            transport=transport,
            action=action,
            parameters=parameters,
        )

    async def receive_channel(self, receipt: dict) -> DataEndpoint:
        """接管当前会话所获通道的端点和引用。"""
        return await channel_endpoint.receive_channel(self, receipt)

    def download(
        self, path: str, action: str, parameters: dict
    ) -> AbstractAsyncContextManager[tuple[dict, DataEndpoint]]:
        """打开独立下载，在退出上下文时回收端点和引用。"""
        return channel_endpoint.download(self, path, action, parameters)

    async def query_mapping(self, reference: str) -> dict:
        """查询本会话映射的交付、归还与宿主释放证据。"""
        return (
            await self._request(
                SHARED_MAPPING,
                operation="query",
                protocol_version=MAPPING_VERSION,
                reference=reference,
            )
        ).meta

    @asynccontextmanager
    async def map_readonly(
        self,
        handle: str,
        action: str,
        arguments: Any,
        *,
        capacity: int,
        offset: int = 0,
        deadline: float | None = None,
    ) -> AsyncIterator[ReadOnlyMapping]:
        """领取受权的只读映射，退出上下文即解除本进程视图。"""
        async with self._mapping_view(
            handle,
            action,
            encode_payload(arguments),
            capacity,
            offset,
            mode="snapshot",
            deadline=deadline,
        ) as view:
            yield view

    def _mapping_view(
        self,
        handle,
        action,
        payload,
        capacity,
        offset,
        *,
        mode,
        version=None,
        deadline=None,
        transfer=None,
    ):
        meta = {
            "op": "map",
            "handle": handle,
            "action": action,
            "capacity": capacity,
            "offset": offset,
        }
        if selection := self.session.get(SHARED_MAPPING):
            if selection.get("version") != MAPPING_VERSION or mode not in selection.get(
                "modes", ()
            ):
                raise RemoteError(ErrorRecord("NOT_SUPPORTED", "会话未协商此共享映射类型"))
            meta.update(
                op=SHARED_MAPPING,
                operation="create",
                protocol_version=MAPPING_VERSION,
                mapping_mode=mode,
            )
            if version is not None:
                meta["version"] = version
        elif "mapping_v2" in self.session:
            meta.update(mapping_mode=mode, version=version)
            if transfer is not None:
                meta["mapping_transfer"] = transfer
        if deadline is not None:
            meta["deadline"] = deadline

        return receive_mapping(self.rpc, meta, payload, self._mapping_requests)

    @property
    def supports_mapping_windows(self) -> bool:
        """核对当前会话是否可顺序读取共享映射。"""
        selected = self.session.get(SHARED_MAPPING)
        if selected is not None:
            return selected.get("version") == MAPPING_VERSION and "window" in selected.get(
                "modes", ()
            )
        return "mapping_v2" in self.session

    @asynccontextmanager
    async def map_windows(
        self,
        handle: str,
        action: str,
        arguments: Any,
        *,
        capacity: int | None = None,
        offset: int = 0,
        deadline: float | None = None,
    ) -> AsyncIterator[AsyncIterator[ReadOnlyMapping]]:
        """逐窗读取；归还当前视图后才领取下一窗，提前退出也解除映射。"""

        selected = self.session.get(SHARED_MAPPING)
        capabilities = selected or self.session.get("mapping_v2", {})
        negotiated = capabilities.get("window_bytes", MAX_MAPPING_BYTES)
        capacity = negotiated if capacity is None else min(capacity, negotiated)
        payload = encode_payload(arguments)
        transfer = uuid4().hex

        async def windows() -> AsyncIterator[ReadOnlyMapping]:
            position = offset
            version = None
            issued = None
            try:
                while True:
                    if issued is None:
                        view = self._mapping_view(
                            handle,
                            action,
                            payload,
                            capacity,
                            position,
                            mode="window",
                            version=version,
                            deadline=deadline,
                            transfer=transfer,
                        )
                    else:
                        meta = {
                            "op": SHARED_MAPPING,
                            "operation": "next",
                            "protocol_version": MAPPING_VERSION,
                            "transfer": issued,
                        }
                        if deadline is not None:
                            meta["deadline"] = deadline
                        view = receive_mapping(self.rpc, meta, None, self._mapping_requests)
                    async with view as window:
                        if selected and window.transfer is None:
                            raise RemoteError(
                                ErrorRecord("PROTOCOL_ERROR", "内核未返回连续传输标识")
                            )
                        issued = window.transfer
                        position += len(window.data)
                        version = window.version
                        yield window
                        if window.eof:
                            return
            finally:
                if issued is not None:
                    with suppress(RemoteError, OSError, TimeoutError):
                        await self._request(
                            SHARED_MAPPING,
                            operation="close_transfer",
                            protocol_version=MAPPING_VERSION,
                            transfer=issued,
                        )

        sequence = windows()
        try:
            yield sequence
        finally:
            await sequence.aclose()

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

    async def wait(
        self, invocation: str, *, timeout_ms: int = 2000, observe_only: bool = False
    ) -> CallResult:
        """处理器中的单项等待声明同步依赖。只观察结果时指定 observe_only。"""
        link = synchronous(self.session) if timeout_ms and not observe_only else {}
        reply = await self._request("wait", invocation=invocation, timeout_ms=timeout_ms, **link)
        return CallResult.from_reply(invocation, reply)

    async def close(self, reference: str) -> dict:
        return (await self._request("close", reference=reference)).meta

    async def call(self, handle: str, action: str, arguments: Any) -> Any:
        """组合 invoke/wait/close，不增加基础入口。"""
        reply = await self._request(
            "invoke",
            handle=handle,
            action=action,
            payload=encode_payload(arguments),
            deadline=None,
            **synchronous(self.session),
        )
        invocation = reply.meta["invocation_id"]
        async with closing_reference(self, invocation):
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
                raise RemoteError(result.error, receipt=result)
            if result.delivery_status != "DELIVERED":
                message = (
                    "等待回执超出消息上限"
                    if result.delivery_status == "MESSAGE_TOO_LARGE"
                    else "调用结果交付失败"
                )
                raise RemoteError(ErrorRecord(result.delivery_status, message), receipt=result)
            return result.value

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
        """读取同一时点的全部进程域、待裁定请求和修订。"""
        return await read_snapshot(self)

    async def wait_domain(self, domain, *, timeout_ms=200) -> dict:
        return await self.call(
            self.session["proc_handle"], "wait", {"domain": domain, "timeout_ms": timeout_ms}
        )

    async def drain(self, domain, *, timeout_ms=50) -> dict:
        return await self.call(
            self.session["proc_handle"], "drain", {"domain": domain, "timeout_ms": timeout_ms}
        )

    async def ack_policy(self, record, decision) -> dict:
        identity = {key: record[key] for key in ("invocation_id", "domain_id")}
        return await self.call(
            self.session["proc_handle"], "ack_policy", {**identity, "decision": decision}
        )

    async def wait_supervision(self, *, timeout_ms=200) -> dict:
        target = {"kind": "supervision", "reference": self.session["supervision_events"]}
        result = await self.wait_any([target], timeout_ms=timeout_ms)
        return result["event"]

    async def stats(self) -> dict:
        return await self.call(self.session["sys_handle"], "stats", {})

    async def mapping_policy_status(self) -> dict:
        """读取安装代的 Shared Mapping 接纳与排空状态。"""
        return (
            await self._request(
                SHARED_MAPPING,
                operation="policy_status",
                protocol_version=MAPPING_VERSION,
                admin_cap=self.session.get("proc_handle"),
            )
        ).meta

    async def configure_mapping(self, mode: str, *, drain_timeout_ms: int | None = None) -> dict:
        """使用引导会话关闭新映射接纳或开启新接纳代。"""
        options = {} if drain_timeout_ms is None else {"drain_timeout_ms": drain_timeout_ms}
        return (
            await self._request(
                SHARED_MAPPING,
                operation="policy_configure",
                protocol_version=MAPPING_VERSION,
                admin_cap=self.session.get("proc_handle"),
                mode=mode,
                **options,
            )
        ).meta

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
