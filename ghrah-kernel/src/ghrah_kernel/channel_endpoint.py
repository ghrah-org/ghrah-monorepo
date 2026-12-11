# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""统一持有宿主数据 FD 与其 E1 端点引用。"""

import asyncio
import socket
from contextlib import suppress
from typing import TYPE_CHECKING, Self

from .client import RemoteError

if TYPE_CHECKING:
    from .kernel_client import KernelClient


class DataEndpoint:
    """通过独立 socket 传输数据，使用 E1 完成端点关闭。"""

    def __init__(self, caller: KernelClient, reference: str, socket_: socket.socket) -> None:
        self._caller = caller
        self._reference = reference
        self._socket = socket_
        self._closing: asyncio.Task | None = None

    async def read(self, maximum: int) -> bytes:
        """读取至多指定字节，流结束时返回空字节串。"""
        return await asyncio.get_running_loop().sock_recv(self._socket, maximum)

    async def write(self, data: bytes) -> None:
        """写入完整字节串，发送受限时等待接收方。"""
        await asyncio.get_running_loop().sock_sendall(self._socket, data)

    async def aclose(self) -> None:
        """关闭两个层面的引用，多次关闭共享同一次收尾。"""
        if self._closing is None:
            self._closing = asyncio.create_task(self._close())
        await asyncio.shield(self._closing)

    async def _close(self) -> None:
        try:
            with suppress(RemoteError, OSError, TimeoutError):
                await self._caller.close(self._reference)
        finally:
            self._socket.close()

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.aclose()
