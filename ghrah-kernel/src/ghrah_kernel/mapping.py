# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""共享映射的宿主交接与 SDK 视图。控制连接不承载正文。"""

import array
import asyncio
import mmap
import os
import socket
import struct
from collections.abc import Callable
from dataclasses import dataclass

from .client import RemoteError
from .protocol import ErrorRecord

MAX_MAPPING_BYTES = 4 * 1024 * 1024
DELIVERY_SECONDS = 2
_FD_SIZE = array.array("i").itemsize
_CREDENTIALS = struct.Struct("=iII")


@dataclass(frozen=True, slots=True)
class MappingWindow:
    """Provider 写入的有效前缀及序列是否结束。"""

    length: int
    eof: bool = True


@dataclass(frozen=True, slots=True)
class ReadOnlyMapping:
    """仅在 SDK 映射上下文内有效的只读视图。"""

    data: memoryview
    eof: bool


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
                    return True
    except OSError, TimeoutError:
        return False


async def receive_descriptor(offer: dict) -> int:
    """核对交付进程，并以 close-on-exec 收取单个描述符。"""
    try:
        with _closing_socket() as connection:
            async with asyncio.timeout(DELIVERY_SECONDS):
                return await _receive(connection, offer)
    except (OSError, TimeoutError) as exc:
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


def map_descriptor(fd: int, length: int, *, write: bool = False) -> mmap.mmap:
    """建立共享视图，随后释放收到的宿主描述符。"""
    try:
        return mmap.mmap(
            fd, length, access=mmap.ACCESS_WRITE if write else mmap.ACCESS_READ, trackfd=False
        )
    finally:
        os.close(fd)
