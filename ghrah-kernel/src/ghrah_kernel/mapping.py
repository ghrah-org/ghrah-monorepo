# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""共享映射的宿主交接与 SDK 视图。控制连接不承载正文。"""

import array
import asyncio
import errno
import mmap
import os
import socket
import struct
import sys
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
from typing import TYPE_CHECKING

from .client import RemoteError, RpcClient
from .protocol import ErrorRecord

if TYPE_CHECKING:
    from .windows_mapping import MappingView

MAX_MAPPING_BYTES = 4 * 1024 * 1024
MAX_MAPPING_OFFSET = (1 << 64) - 1
DELIVERY_SECONDS = 2
_FD_SIZE = array.array("i").itemsize
_CREDENTIALS = struct.Struct("=iII")


@dataclass(frozen=True, slots=True)
class MappingWindow:
    """Provider 写入的有效前缀及序列是否结束。"""

    length: int
    eof: bool = True
    version: str | None = None


@dataclass(frozen=True, slots=True)
class ReadOnlyMapping:
    """仅在 SDK 映射上下文内有效的只读视图。"""

    data: memoryview
    eof: bool
    version: str | None = None


def _peer(connection: socket.socket) -> tuple[int, int]:
    pid, uid, _ = _CREDENTIALS.unpack(
        connection.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, _CREDENTIALS.size)
    )
    return pid, uid


async def offer_descriptor(
    listener: socket.socket,
    token: bytes,
    fd: int,
    pid: int | None,
    authorize: Callable[[], None],
    delivered: Callable[[], None] | None = None,
) -> bool:
    """一次性交付；最后一次核对与宿主发送之间没有 await。"""
    loop = asyncio.get_running_loop()
    try:
        async with asyncio.timeout(DELIVERY_SECONDS):
            while True:
                connection, _ = await loop.sock_accept(listener)
                with connection:
                    connection.setblocking(False)
                    peer, uid = _peer(connection)
                    if uid != os.getuid() or (pid is not None and peer != pid):
                        continue
                    presented = bytearray()
                    try:
                        async with asyncio.timeout(0.25):
                            while len(presented) < len(token):
                                block = await loop.sock_recv(
                                    connection, len(token) - len(presented)
                                )
                                if not block:
                                    break
                                presented.extend(block)
                    except OSError, TimeoutError:
                        continue
                    if presented != token:
                        continue
                    authorize()
                    connection.sendmsg(
                        [b"M"], [(socket.SOL_SOCKET, socket.SCM_RIGHTS, array.array("i", [fd]))]
                    )
                    if delivered is not None:
                        delivered()
                    return True
    except OSError, TimeoutError:
        return False


async def receive_descriptor(offer: dict) -> int:
    """核对交付进程，并收取一个不可继承的宿主描述符。"""
    try:
        if sys.platform == "win32" and offer.get("transport") == "windows":
            from .windows_mapping import receive_handle

            return await receive_handle(offer)
        with _closing_socket() as connection:
            async with asyncio.timeout(DELIVERY_SECONDS):
                return await _receive(connection, offer)
    except (OSError, TimeoutError) as exc:
        if isinstance(exc, OSError) and mapping_resource_error(exc):
            raise RemoteError(ErrorRecord("MAPPING_RESOURCE_EXHAUSTED", str(exc))) from exc
        raise RemoteError(ErrorRecord("MAPPING_UNAVAILABLE", "映射交付已结束")) from exc


async def _receive(connection: socket.socket, offer: dict) -> int:
    loop = asyncio.get_running_loop()
    await loop.sock_connect(connection, "\0" + offer["address"])
    if _peer(connection) != (offer["kernel_pid"], os.getuid()):
        raise OSError("映射交付进程不匹配")
    await loop.sock_sendall(connection, bytes.fromhex(offer["token"]))
    ready = loop.create_future()

    def readable():
        if not ready.done():
            ready.set_result(None)

    loop.add_reader(connection.fileno(), readable)
    try:
        await ready
    finally:
        loop.remove_reader(connection.fileno())
    message, control, flags, _ = connection.recvmsg(
        1, socket.CMSG_SPACE(_FD_SIZE), socket.MSG_CMSG_CLOEXEC
    )
    fds = array.array("i")
    for level, kind, data in control:
        if (level, kind) == (socket.SOL_SOCKET, socket.SCM_RIGHTS):
            fds.frombytes(data[: len(data) // _FD_SIZE * _FD_SIZE])
    if message == b"M" and not flags & socket.MSG_CTRUNC and len(fds) == 1:
        return fds[0]
    for fd in fds:
        os.close(fd)
    raise RemoteError(ErrorRecord("MAPPING_UNAVAILABLE", "映射描述符交付未完成"))


def _closing_socket() -> socket.socket:
    connection = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    connection.setblocking(False)
    return connection


def map_descriptor(fd: int, length: int, *, write: bool = False) -> mmap.mmap | MappingView:
    """建立共享视图，随后释放收到的宿主描述符。"""
    if sys.platform == "win32":
        from .windows_mapping import MappingView, close_handle

        try:
            return MappingView(fd, length, write=write)
        finally:
            close_handle(fd)
    try:
        return mmap.mmap(
            fd, length, access=mmap.ACCESS_WRITE if write else mmap.ACCESS_READ, trackfd=False
        )
    finally:
        os.close(fd)


def mapping_resource_error(exc: OSError) -> bool:
    """判断宿主是否拒绝为映射分配资源。"""
    return exc.errno in (errno.ENOMEM, errno.ENOSPC, errno.EMFILE, errno.ENFILE, errno.EFBIG) or (
        getattr(exc, "winerror", None) in (4, 8, 14, 39, 112, 1450, 1455)
    )


@asynccontextmanager
async def receive_mapping(
    rpc: RpcClient,
    meta: dict,
    payload: bytes,
    admission: asyncio.Semaphore,
) -> AsyncIterator[ReadOnlyMapping]:
    """领取只读映射，在宿主视图解除后归还额度。"""
    formal = "mapping_mode" in meta

    async def control(**fields):
        response = await rpc.exchange({"op": "map", **fields}, timeout=4)
        if response.error is not None:
            raise RemoteError(response.error)

    request_id = None
    reference = None
    region = None
    received = False

    def prepare(request):
        nonlocal request_id
        request_id = request.req_id

    try:
        async with admission:
            reply = await rpc.exchange(
                meta,
                payload,
                prepare=prepare,
                timeout=None if formal else 4,
            )
        if reply.error is not None:
            raise RemoteError(reply.error)
        reference = reply.meta.get("reference")
        length = reply.meta["length"]
        try:
            fd = await receive_descriptor(reply.meta["data_offer"])
            received = True
        except RemoteError as exc:
            if reference is not None and exc.code == "MAPPING_UNAVAILABLE":
                raise RemoteError(
                    ErrorRecord("MAPPING_DELIVERY_UNKNOWN", "未能确认宿主交付")
                ) from exc
            raise
        try:
            region = map_descriptor(fd, max(1, length))
        except OSError as exc:
            code = (
                "MAPPING_RESOURCE_EXHAUSTED"
                if mapping_resource_error(exc)
                else "MAPPING_UNAVAILABLE"
            )
            raise RemoteError(ErrorRecord(code, str(exc))) from exc
        if reference is not None:
            await control(claim_mapping=reference)
        with memoryview(region)[:length] as data:
            yield ReadOnlyMapping(data, reply.meta["eof"], reply.meta.get("version"))
    finally:
        if region is not None:
            region.close()
        if formal and request_id is not None:
            if reference is not None and received:
                with suppress(RemoteError, OSError, TimeoutError):
                    await control(release_mapping=reference)
            if region is None:
                with suppress(RemoteError, OSError, TimeoutError):
                    await control(cancel_mapping=request_id)
