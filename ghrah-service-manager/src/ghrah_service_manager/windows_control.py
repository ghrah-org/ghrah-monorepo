# SPDX-License-Identifier: Apache-2.0

"""在本地命名管道上承载 Init 管理协议。"""

import _winapi
import asyncio
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager, suppress

from ghrah_kernel.windows_pipe import WindowsPipe, connect_pipe, pipe_listener

logger = logging.getLogger(__name__)


def _line(pipe: WindowsPipe, limit: int, timeout: int) -> bytes:
    data = bytearray()
    while len(data) < limit:
        part = pipe.read(min(4096, limit - len(data)), timeout=timeout)
        if not part:
            raise EOFError("管理管道提前关闭")
        data += part
        if b"\n" in part:
            return bytes(data).split(b"\n", 1)[0]
    raise ValueError("管理协议消息超过长度上限")


@asynccontextmanager
async def serve_pipe(
    address: str, reply: Callable[[bytes], Awaitable[bytes]]
) -> AsyncIterator[None]:
    """接纳本地管理请求，退出时取消正在等待的管道操作。"""
    with pipe_listener(address) as pipe:

        async def serve() -> None:
            while True:
                await asyncio.to_thread(pipe.accept)
                try:
                    payload = await asyncio.to_thread(_line, pipe, 4096, 3000)
                    await asyncio.to_thread(pipe.write, await reply(payload), timeout=3000)
                    # 客户端读完响应后关闭。等待 EOF 再断开，以免丢弃最后一行。
                    await asyncio.to_thread(pipe.read, 1, timeout=1000)
                except (EOFError, OSError, ValueError) as exc:
                    logger.debug("管理管道连接结束：%s", exc)
                finally:
                    pipe.disconnect()

        task = asyncio.create_task(serve())
        try:
            yield
        finally:
            task.cancel()
            pipe.shutdown()
            with suppress(asyncio.CancelledError):
                await task


def request_pipe(address: str, payload: bytes) -> bytes:
    """通过受限管道提交一行 JSON 并读取一行回执。"""
    try:
        pipe = connect_pipe(address)
    except OSError as exc:
        if exc.winerror != 231:  # ERROR_PIPE_BUSY
            raise
        _winapi.WaitNamedPipe(address, 1000)
        pipe = connect_pipe(address)
    with pipe:
        pipe.write(payload, timeout=3000)
        return _line(pipe, 1024 * 1024, 3000)
