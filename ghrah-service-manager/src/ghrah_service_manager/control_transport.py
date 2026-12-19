# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""普通管理和受信 Agent 控制共用的本地单行传输，不解释协议字段。"""

import asyncio
import os
import socket
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager, suppress
from pathlib import Path

Reply = Callable[[bytes], Awaitable[bytes]]
LINE_BYTES = 4096


async def _respond(
    reply: Reply, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
) -> None:
    try:
        try:
            async with asyncio.timeout(3):
                data = await reader.readuntil(b"\n")
        except asyncio.IncompleteReadError, asyncio.LimitOverrunError, OSError:
            # 无完整帧时只允许生成该入口自己的协议错误。
            data = b""
        writer.write(await reply(data.removesuffix(b"\n")))
        await writer.drain()
    finally:
        writer.close()
        with suppress(OSError):
            await writer.wait_closed()


@asynccontextmanager
async def serve_lines(path: Path | str, reply: Reply) -> AsyncIterator[None]:
    """两种本地传输将完整的请求行交给同一入口，限制包含换行符。"""
    if os.name == "nt":
        from .windows_control import serve_pipe

        async with serve_pipe(str(path), reply):
            yield
        return
    path = Path(path)
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as listener:
        listener.bind(str(path))
        try:
            path.chmod(0o600)
            server = await asyncio.start_unix_server(
                lambda reader, writer: _respond(reply, reader, writer),
                sock=listener,
                limit=LINE_BYTES - 1,
            )
            try:
                yield
            finally:
                server.close()
                server.close_clients()
                await server.wait_closed()
        finally:
            path.unlink(missing_ok=True)
