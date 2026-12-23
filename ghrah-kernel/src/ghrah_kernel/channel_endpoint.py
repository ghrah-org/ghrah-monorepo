# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""统一持有宿主数据 FD 与其 E1 端点引用。"""

import asyncio
import secrets
import socket
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from typing import TYPE_CHECKING, Self

from .client import RemoteError
from .direct_download import TRANSPORT, receive_direct_download
from .protocol import ErrorRecord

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


async def channel(
    caller: KernelClient,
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
        info = await caller.call(caller.session["sys_handle"], "info", {})
        if transport not in info.get("channel_transports", []):
            raise RemoteError(ErrorRecord("NOT_SUPPORTED", "内核未公布此通道传输方式"))
        options = {"transport": transport}
        if action is not None:
            options["action"] = action
        if parameters is not None:
            options["parameters"] = parameters
    return (await caller._request("channel", handle=handle, direction=direction, **options)).meta


async def receive_channel(caller: KernelClient, receipt: dict) -> DataEndpoint:
    """在接收会话上领取原请求授予的端点，并一并接管其引用。"""
    if receipt.get("transport") != TRANSPORT:
        raise ValueError("回执不是可直传的通道")
    reference = receipt["handle_id"]
    claim = await caller._request(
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
            await caller.close(reference)
        raise
    return DataEndpoint(caller, reference, endpoint)


@asynccontextmanager
async def download(
    caller: KernelClient, path: str, action: str, parameters: dict
) -> AsyncIterator[tuple[dict, DataEndpoint]]:
    """以暂用资源引用申请并领取下载，退出时完整收尾。"""
    handle = await caller.open(path, actions=[action])
    cancelled = False
    try:
        receipt = await caller.channel(
            handle,
            direction="download",
            transport=TRANSPORT,
            action=action,
            parameters=parameters,
        )
        async with await caller.receive_channel(receipt) as endpoint:
            yield receipt["data_metadata"], endpoint
    except asyncio.CancelledError, TimeoutError:
        cancelled = True
        raise
    finally:

        async def finish():
            if cancelled:
                # 回执可能尚未到达，撤回源引用可清除在途端点。
                with suppress(RemoteError, OSError, TimeoutError):
                    await caller.revoke({"type": "handle", "handle": handle})
            with suppress(RemoteError, OSError, TimeoutError):
                await caller.close(handle)

        await asyncio.shield(asyncio.create_task(finish()))
