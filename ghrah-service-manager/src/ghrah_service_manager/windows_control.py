# SPDX-License-Identifier: Apache-2.0

"""在本地命名管道上承载 Init 管理协议。"""

import asyncio
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager, suppress

from ghrah_kernel.windows_pipe import pipe_listener, read_line

from .control_transport import LINE_BYTES

logger = logging.getLogger(__name__)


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
                    try:
                        payload = await asyncio.to_thread(read_line, pipe, LINE_BYTES, 3000)
                    except ValueError:
                        payload = b""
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
