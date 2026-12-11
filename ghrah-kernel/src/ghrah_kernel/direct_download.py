# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""Linux 只读下载的本机描述符交接与客户端收取。"""

import array
import asyncio
import os
import secrets
import socket
import struct
import sys
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass, replace

TRANSPORT = "unix-fd"
CHANNEL_DELIVERY_TIMEOUT_SECONDS = 4
_ADDRESS_PREFIX = "ghrah-download-"
_TOKEN_BYTES = 32
_HANDOFF_SECONDS = 3
_MAX_PENDING_HANDOFFS = 4
_FD_SIZE = array.array("i").itemsize


@dataclass(frozen=True, slots=True)
class _Offer:
    endpoint: socket.socket
    direction: str
    authorize: Callable[[], bool]
    pid: int | None
    armed: bool = False


class DirectDownload:
    """交付单向 socketpair 的两端，并保留停止发送的能力。"""

    def __init__(self) -> None:
        self._loop = asyncio.get_running_loop()
        self._offers: dict[bytes, _Offer] = {}
        self._pending: set[asyncio.Task[None]] = set()
        self.delivered: set[str] = set()
        self._address = _ADDRESS_PREFIX + secrets.token_hex(16)
        self._listener: socket.socket | None = None
        self._reader, self._writer = socket.socketpair()
        try:
            self._reader.shutdown(socket.SHUT_WR)
            self._writer.shutdown(socket.SHUT_RD)
            listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            self._listener = listener
            listener.setblocking(False)
            listener.bind("\0" + self._address)
            listener.listen(_MAX_PENDING_HANDOFFS)
            self._loop.add_reader(listener.fileno(), self._accept, listener)
        except BaseException:
            self.stop()
            raise

    def offer(
        self, direction: str, authorize: Callable[[], bool], *, pid: int | None, nonce: bytes
    ) -> dict[str, str | int] | None:
        """在接收会话的控制请求上登记一次性握手，随后才允许交付。"""
        if direction in self.delivered or any(
            x.direction == direction for x in self._offers.values()
        ):
            return None
        if nonce in self._offers:
            return None
        endpoint = self._reader if direction == "read" else self._writer
        self._offers[nonce] = _Offer(endpoint, direction, authorize, pid)
        return {"address": self._address, "token": nonce.hex(), "kernel_pid": os.getpid()}

    def arm(self, token: str) -> bool:
        """仅在领取回执获得实际发送位置后允许描述符交接。"""
        nonce = bytes.fromhex(token)
        if (offer := self._offers.get(nonce)) is None:
            return False
        self._offers[nonce] = replace(offer, armed=True)
        return True

    def _accept(self, listener: socket.socket) -> None:
        try:
            conn, _ = listener.accept()
        except BlockingIOError:
            return
        if len(self._pending) >= _MAX_PENDING_HANDOFFS:
            conn.close()
            return
        conn.setblocking(False)
        task = self._loop.create_task(self._handoff(conn))
        self._pending.add(task)

        def finished(done: asyncio.Task[None]) -> None:
            conn.close()
            self._pending.discard(done)

        task.add_done_callback(finished)

    async def _handoff(self, conn: socket.socket) -> None:
        try:
            pid, uid, _ = struct.unpack(
                "3i", conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"))
            )
            if uid != os.getuid():
                return
            token = bytearray()
            async with asyncio.timeout(_HANDOFF_SECONDS):
                while len(token) < _TOKEN_BYTES:
                    block = await self._loop.sock_recv(conn, _TOKEN_BYTES - len(token))
                    if not block:
                        return
                    token.extend(block)
            key = bytes(token)
            offer = self._offers.get(key)
            if offer is None or not offer.armed or (offer.pid is not None and offer.pid != pid):
                return
            if not offer.authorize():
                return
            # 从授权复核到描述符交付没有让出事件循环。
            conn.sendmsg(
                [b"D"],
                [
                    (
                        socket.SOL_SOCKET,
                        socket.SCM_RIGHTS,
                        array.array("i", [offer.endpoint.fileno()]),
                    )
                ],
            )
            del self._offers[key]
            self.delivered.add(offer.direction)
            if len(self.delivered) == 2:
                self._close_listener()
        except OSError, TimeoutError:
            return

    def _close_listener(self) -> None:
        listener, self._listener = self._listener, None
        if listener is not None:
            self._loop.remove_reader(listener.fileno())
            listener.close()

    def close_end(self, direction: str) -> None:
        """结束一端。发送端结束时，已经交付的字节可继续被接收。"""
        for key, offer in list(self._offers.items()):
            if offer.direction == direction:
                del self._offers[key]
        if len(self.delivered | {direction}) == 2:
            self._close_listener()
        endpoint = self._reader if direction == "read" else self._writer
        with suppress(OSError):
            endpoint.shutdown(socket.SHUT_RD if direction == "read" else socket.SHUT_WR)
        # 保留内核侧描述符，直到双端都关闭或撤回；撤回时仍能 shutdown。

    def stop(self) -> None:
        """撤回尚未收取的许可，并停止两个已交付端点。"""
        self._offers.clear()
        self._close_listener()
        for task in list(self._pending):
            task.cancel()
        for endpoint in (self._reader, self._writer):
            with suppress(OSError):
                endpoint.shutdown(socket.SHUT_RDWR)
            endpoint.close()


async def receive_direct_download(offer: dict) -> socket.socket:
    """收取已授权的单向数据端点；返回的非阻塞 socket 由调用者关闭。"""
    if sys.platform != "linux":
        raise OSError("独立下载通道目前仅支持 Linux")
    address = offer["address"]
    token = bytes.fromhex(offer["token"])
    kernel_pid = offer["kernel_pid"]
    if (
        not address.startswith(_ADDRESS_PREFIX)
        or len(address) != len(_ADDRESS_PREFIX) + 32
        or any(ch not in "0123456789abcdef" for ch in address.removeprefix(_ADDRESS_PREFIX))
        or len(token) != _TOKEN_BYTES
        or type(kernel_pid) is not int
        or kernel_pid <= 0
    ):
        raise ValueError("数据通道交接凭证无效")
    descriptors = array.array("i")
    loop = asyncio.get_running_loop()
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
        conn.setblocking(False)
        try:
            async with asyncio.timeout(_HANDOFF_SECONDS):
                await loop.sock_connect(conn, "\0" + address)
                pid, uid, _ = struct.unpack(
                    "3i",
                    conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i")),
                )
                if pid != kernel_pid or uid != os.getuid():
                    raise ConnectionError("数据通道交接地址不属于内核")
                await loop.sock_sendall(conn, token)
                ready = loop.create_future()
                loop.add_reader(conn.fileno(), _mark_ready, ready)
                try:
                    await ready
                    data, controls, flags, _ = conn.recvmsg(
                        1, socket.CMSG_SPACE(_FD_SIZE), socket.MSG_CMSG_CLOEXEC
                    )
                finally:
                    loop.remove_reader(conn.fileno())
            for level, kind, value in controls:
                if level == socket.SOL_SOCKET and kind == socket.SCM_RIGHTS:
                    descriptors.frombytes(value[: len(value) - len(value) % _FD_SIZE])
            if data != b"D" or flags & socket.MSG_CTRUNC or len(descriptors) != 1:
                raise ConnectionError("数据通道凭证失效或未交付")
            endpoint = socket.socket(fileno=descriptors[0])
            descriptors.pop()
            try:
                endpoint.setblocking(False)
            except BaseException:
                endpoint.close()
                raise
            return endpoint
        finally:
            for fd in descriptors:
                os.close(fd)


def _mark_ready(ready: asyncio.Future[None]) -> None:
    if not ready.done():
        ready.set_result(None)
