# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""普通调用参数的单写者暂存和只读领取。"""

import hashlib
import mmap
import os
import time
from contextlib import closing, suppress

from .client import InvokeRejectedError, RemoteError, RpcClient
from .mapping import receive_descriptor
from .mapping_contract import MAPPING_VERSION, SHARED_MAPPING
from .payloads import decode_payload
from .protocol import Envelope, ErrorRecord, encode_envelope
from .rpc_payload import (
    MAX_SEQUENCE,
    REFERENCE,
    REQUESTS,
    RPC_PAYLOAD,
    inline_budget,
    reference_error,
    valid_versioned_ref,
)

_COMMON = {"op": SHARED_MAPPING, "protocol_version": MAPPING_VERSION}


def request_capacity() -> int:
    """限制受管端点可编解码的单份请求快照字节数。"""
    size = int(os.getenv("GHRAH_RPC_REQUEST_BYTES", 64 << 20))
    if size <= 0:
        raise ValueError("GHRAH_RPC_REQUEST_BYTES 必须为正整数")
    return size


class RequestError(RemoteError):
    """暂存失败或提交确认丢失。确认丢失时仅可查询原调用。"""

    def __init__(self, code: str, invocation: str | None = None):
        super().__init__(ErrorRecord(code, "请求交付失败"))
        self.invocation_id = invocation

    async def abandon(self, rpc: RpcClient) -> None:
        """上层放弃查询时关闭原观察记录，保留效果未知的判断。"""
        if self.invocation_id:
            with suppress(RemoteError, OSError):
                await rpc.exchange({"op": "close", "reference": self.invocation_id})


def mapped_limits(rpc: RpcClient, receipt: dict, limits: dict) -> dict:
    """打开时一次计算首跳上界，小请求继续使用原 E1。"""
    if "request" not in receipt[RPC_PAYLOAD]["mapped_directions"]:
        return {}
    mapped = {}
    for action, limit in limits.items():
        meta = {"op": "invoke", "handle": receipt["handle_id"], "action": action, "deadline": 0.0}
        first = inline_budget(Envelope("request", MAX_SEQUENCE, meta), rpc.endpoint.max_bytes)
        mapped[action] = min(first, limit)
    return mapped


def needs_mapping(rpc: RpcClient, parameters: dict, payload: bytes | None, mapped: dict) -> bool:
    """同步声明只占第一跳预算，不能越过下游或协商的内联上限。"""
    limit = mapped.get(parameters.get("action"))
    if limit is None or payload is None:
        return False
    if "sync_parent" in parameters:
        frame = Envelope("request", MAX_SEQUENCE, {"op": "invoke", **parameters})
        limit = min(limit, inline_budget(frame, rpc.endpoint.max_bytes))
    return len(payload) > limit


async def _exchange(rpc, operation, **meta):
    reply = await rpc.exchange(
        {**_COMMON, "operation": operation, **meta},
        timeout=4,
        creates_invocation=operation == "rpc_reserve",
    )
    if reply.error:
        raise RemoteError(reply.error)
    return reply


def _windows(fd: int, size: int, window: int, deadline: float | None, *, write: bool):
    """逐窗映射定长快照。页对齐前缀不交给编解码器，推进前先关闭当前窗。"""
    try:
        if os.fstat(fd).st_size != size:
            raise RequestError("PROTOCOL_ERROR")
        access = mmap.ACCESS_WRITE if write else mmap.ACCESS_READ
        for start in range(0, size, window):
            if deadline is not None and time.monotonic() >= deadline:
                raise RequestError("TIMED_OUT")
            skip = start % mmap.ALLOCATIONGRANULARITY
            length = min(window, size - start)
            with (
                mmap.mmap(
                    fd, skip + length, access=access, offset=start - skip, trackfd=False
                ) as region,
                memoryview(region)[skip:] as view,
            ):
                yield start, view
    finally:
        os.close(fd)


def _write(fd: int, body: bytes, window: int, deadline: float | None) -> None:
    with (
        closing(_windows(fd, len(body), window, deadline, write=True)) as windows,
        memoryview(body) as data,
    ):
        for start, part in windows:
            part[:] = data[start : start + len(part)]


async def submit(rpc: RpcClient, selection: dict, parameters: dict, body: bytes) -> Envelope:
    """预留、写入、提交。确认不明只查询，不重发提交或重新调用。"""
    if len(body) > request_capacity():
        raise RequestError("MAPPING_QUOTA_EXCEEDED")
    key = None
    committed = False
    uncertain = False
    try:
        reserved = await _exchange(
            rpc,
            "rpc_reserve",
            **parameters,
            length=len(body),
            sha256=hashlib.sha256(body).hexdigest(),
            admission_generation=selection["admission_generation"],
        )
        meta = reserved.meta
        key = meta["invocation_id"]
        if type(meta.get("window_bytes")) is not int or meta["window_bytes"] <= 0:
            raise RequestError("PROTOCOL_ERROR")
        fd = await receive_descriptor(meta["data_offer"])
        _write(fd, body, meta["window_bytes"], parameters["deadline"])
        proof = {"invocation": key, "reference": meta["reference"]}
        try:
            reply = await _exchange(rpc, "rpc_commit", **proof)
        except OSError:
            uncertain = True
            try:
                reply = await _exchange(rpc, "rpc_query", **proof)
            except (RemoteError, OSError) as exc:
                raise RequestError("MAPPING_DELIVERY_UNKNOWN", key) from exc
            if not reply.meta["committed"]:
                raise RequestError("MAPPING_DELIVERY_UNKNOWN", key)
        committed = True
        return reply
    except RequestError:
        raise
    except RemoteError as exc:
        if key is None and exc.code in {"WAIT_CYCLE", "INVALID_DEPENDENCY", "DEPENDENCY_BUSY"}:
            raise InvokeRejectedError(ErrorRecord(exc.code, str(exc))) from exc
        raise RequestError(exc.code) from exc
    except (OSError, ValueError, MemoryError) as exc:
        raise RequestError("MAPPING_UNAVAILABLE") from exc
    finally:
        if key and not committed and not uncertain:
            with suppress(RemoteError, OSError):
                await rpc.exchange({"op": "close", "reference": key})


async def receive_request(request: Envelope, endpoint, allowed: bool, maximum: int) -> object:
    """按版本复核只读快照。完成宿主归还后才允许进入处理器。"""
    meta = request.meta
    delivery = meta.get(REQUESTS)
    if REFERENCE not in meta or not isinstance(delivery, dict):
        raise RemoteError(ErrorRecord("NOT_SUPPORTED", "未协商请求映射"))
    generation = delivery.get("admission_generation")
    if code := reference_error(request, "request", allowed=allowed, generation=generation):
        raise RemoteError(ErrorRecord(code, "请求引用与派发不符"))
    ref = meta[REFERENCE]
    size = ref["length"]
    window = delivery["window_bytes"]
    if not valid_versioned_ref(ref) or type(window) is not int or window <= 0:
        raise RemoteError(ErrorRecord("PROTOCOL_ERROR", "请求窗口或版本无效"))
    if size > maximum:
        raise RemoteError(ErrorRecord("MAPPING_QUOTA_EXCEEDED", "请求解码额度不足"))
    deadline = meta["context"].get("deadline")
    fd = await receive_descriptor(delivery["data_offer"])
    with closing(_windows(fd, size, window, deadline, write=False)) as windows:
        data = bytearray()
        digest = hashlib.sha256()
        for _, part in windows:
            digest.update(part)
            data.extend(part)
    await endpoint.send(
        encode_envelope(
            Envelope(
                "event",
                request.req_id,
                {
                    "op": "rpc_return",
                    "invocation_id": meta["invocation_id"],
                    "reference": ref["reference"],
                },
            )
        )
    )
    if len(data) != size or digest.hexdigest() != ref["reference"][33:]:
        raise RemoteError(ErrorRecord("PROTOCOL_ERROR", "请求正文摘要不符"))
    return decode_payload(data)
