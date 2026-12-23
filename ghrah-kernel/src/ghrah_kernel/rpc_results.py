# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""普通调用结果的不可变暂存、只读领取与完整性校验。"""

import asyncio
import hashlib
import time
from contextlib import suppress
from contextvars import ContextVar, Token
from dataclasses import dataclass, replace
from uuid import uuid4

from .client import RemoteError, RpcClient
from .mapping import MappingWindow, receive_mapping
from .mapping_contract import MAPPING_VERSION, SHARED_MAPPING
from .protocol import Envelope, ErrorRecord
from .rpc_payload import (
    REFERENCE,
    RESULT_FAULT,
    RPC_PAYLOAD,
    VERSION,
    Limits,
    inline_budget,
    representation,
    valid_versioned_ref,
)


@dataclass(frozen=True, slots=True)
class _ResultBudget:
    request_id: int
    frame: int
    downstream: int
    mapped: int | None


_result_budget = ContextVar[_ResultBudget]("provider_result_budget")


def write_result_error(size: int) -> str | None:
    """只排除必然超限的写回执。实时占用和实际交付仍由发送路径检查。"""
    budget = _result_budget.get()
    reply = Envelope("response", budget.request_id, {"reported_effect": "EFFECT_OCCURRED"})
    mode = representation(
        size,
        inline_budget(reply, budget.frame),
        budget.downstream,
        mapped=budget.mapped is not None,
    )
    if mode == "MESSAGE_TOO_LARGE":
        return mode
    if mode == "reference" and budget.mapped is not None and size > budget.mapped:
        return "MAPPING_QUOTA_EXCEEDED"
    return None


@dataclass(frozen=True, slots=True)
class Snapshot:
    body: bytes
    reference: str
    binding: tuple
    timer: asyncio.TimerHandle


def _binding(meta: dict) -> tuple:
    return (
        meta["scheme_id"],
        meta["provider_object_id"],
        meta["action"],
        meta["context"]["session_id"],
    )


class FrozenResults:
    """Provider 只在实际需要时保留编码后的 bytes，窗口读取不进入业务处理器。"""

    def __init__(self) -> None:
        self.limits = Limits.load()
        self.items: dict[str, Snapshot] = {}
        self.used = 0

    def bind_budget(self, request: Envelope, limit: int) -> Token[_ResultBudget]:
        """在当前调用内提供已核验的预算，不保留请求正文或使用业务参数。"""
        limits = request.meta.get(RPC_PAYLOAD, {})
        return _result_budget.set(
            _ResultBudget(
                request.req_id,
                limit,
                limits.get("result", limit),
                self.limits.size if "admission_generation" in limits else None,
            )
        )

    def prepare(self, request: Envelope, reply: Envelope, limit: int) -> Envelope:
        """按两跳预算选择表示，超额拒绝仍保留效果报告。"""
        budget = request.meta.get(RPC_PAYLOAD)
        body = reply.opaque_payload
        if not budget or body is None or "admission_generation" not in budget:
            return reply
        if (
            representation(len(body), inline_budget(reply, limit), budget["result"], mapped=True)
            == "inline"
        ):
            return reply
        key = request.meta["invocation_id"]
        if (
            key in self.items
            or self.used + len(body) > self.limits.size
            or len(self.items) >= self.limits.objects
        ):
            return replace(
                reply,
                opaque_payload=None,
                meta={**reply.meta, RESULT_FAULT: "MAPPING_QUOTA_EXCEEDED"},
            )
        token = uuid4().hex + ":" + hashlib.sha256(body).hexdigest()
        ref = {
            "direction": "result",
            "version": VERSION,
            "reference": token,
            "length": len(body),
            "admission_generation": budget["admission_generation"],
        }
        timer = asyncio.get_running_loop().call_later(self.limits.lifetime, self.drop, key)
        self.items[key] = Snapshot(body, token, _binding(request.meta), timer)
        self.used += len(body)
        return replace(reply, meta={**reply.meta, REFERENCE: ref}, opaque_payload=None)

    def drop(self, key: str) -> None:
        """关闭、过期和失联可重复清理。"""
        item = self.items.pop(key, None)
        if item is not None:
            item.timer.cancel()
            self.used -= len(item.body)

    def clear(self) -> None:
        """端点退出时停止全部保留计时器。"""
        for key in list(self.items):
            self.drop(key)

    def read(self, meta: dict, view: memoryview) -> MappingWindow:
        """只向 Kernel 为原实例和会话准备的窗口复制当前版本。"""
        item = self.items.get(meta["result_invocation"])
        if (
            item is None
            or item.reference != meta["result_reference"]
            or item.binding != _binding(meta)
        ):
            raise RemoteError(ErrorRecord("STALE_REFERENCE", "调用结果已失效"))
        offset = meta["offset"]
        if type(offset) is not int or not 0 <= offset < len(item.body):
            raise RemoteError(ErrorRecord("INVALID_ARGUMENT", "结果偏移无效"))
        end = min(offset + len(view), len(item.body))
        view[: end - offset] = memoryview(item.body)[offset:end]
        return MappingWindow(end - offset, end == len(item.body), item.reference)


class ResultReader:
    """每次等待使用独立的传输标识，共享接收进程的工作集上限。"""

    def __init__(self) -> None:
        self.limits = Limits.load()
        self.used = 0
        self.count = 0

    async def receive(self, rpc: RpcClient, slots: asyncio.Semaphore, reply: Envelope) -> Envelope:
        """保留原调用证据，单独报告领取或校验失败。"""
        meta = reply.meta.copy()
        ref = meta.pop(REFERENCE)
        length = ref["length"]
        body = None
        if (
            meta.get("delivery_status") != "DELIVERED"
            or not meta.get("invocation_id")
            or not valid_versioned_ref(ref)
        ):
            meta["delivery_status"] = "PROTOCOL_ERROR"
        elif self.used + length > self.limits.size or self.count >= self.limits.objects:
            meta["delivery_status"] = "MAPPING_QUOTA_EXCEEDED"
        else:
            self.used += length
            self.count += 1
            try:
                body = await self._read(rpc, slots, meta["invocation_id"], ref)
            except RemoteError as exc:
                meta["delivery_status"] = exc.code
            except TimeoutError:
                meta["delivery_status"] = "TIMED_OUT"
            except ConnectionError, OSError:
                meta["delivery_status"] = "MAPPING_DELIVERY_UNKNOWN"
            except MemoryError:
                meta["delivery_status"] = "MAPPING_RESOURCE_EXHAUSTED"
            finally:
                self.count -= 1
                self.used -= length
        return replace(reply, meta=meta, opaque_payload=body)

    async def _read(self, rpc, slots, invocation, ref):
        common = {"op": SHARED_MAPPING, "protocol_version": MAPPING_VERSION}
        request = {
            **common,
            "operation": "rpc_result",
            "invocation": invocation,
            "reference": ref["reference"],
        }
        data = bytearray()
        digest = hashlib.sha256()
        transfer = None
        try:
            while True:
                request["deadline"] = time.monotonic() + self.limits.progress
                async with asyncio.timeout(self.limits.progress):
                    async with receive_mapping(
                        rpc, request, None, slots, require_return=True
                    ) as window:
                        if (
                            not isinstance(window.transfer, str)
                            or not window.transfer
                            or (transfer is not None and window.transfer != transfer)
                        ):
                            raise RemoteError(ErrorRecord("PROTOCOL_ERROR", "结果传输标识不一致"))
                        transfer = window.transfer
                        end = len(data) + len(window.data)
                        if (
                            window.version != ref["reference"]
                            or type(window.offset) is not int
                            or type(window.eof) is not bool
                            or window.offset != len(data)
                            or not window.data
                            or end > ref["length"]
                            or window.eof != (end == ref["length"])
                        ):
                            raise RemoteError(ErrorRecord("PROTOCOL_ERROR", "结果窗口不连续"))
                        data.extend(window.data)
                        digest.update(window.data)
                        if window.eof:
                            if digest.hexdigest() != ref["reference"].partition(":")[2]:
                                raise RemoteError(ErrorRecord("PROTOCOL_ERROR", "结果摘要不一致"))
                            return data
                request = {**common, "operation": "next", "transfer": transfer}
        finally:
            if transfer:
                with suppress(RemoteError, OSError, TimeoutError):
                    await rpc.exchange(
                        {**common, "operation": "close_transfer", "transfer": transfer},
                        timeout=self.limits.progress,
                    )
