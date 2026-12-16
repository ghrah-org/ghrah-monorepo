# SPDX-License-Identifier: Apache-2.0
"""同源连接承载独立桌面。登记通知与命令在同一事件循环内同步应用。"""

import asyncio
from contextlib import suppress

from aiohttp import WSMsgType, web

from ..registry import Registry
from .protocol import dispatch, encode
from .state import Desktop


async def serve_desktop(
    request: web.Request, registry: Registry, *, multi: bool = False
) -> web.WebSocketResponse:
    """以连接界定桌面寿命，关闭连接时结束订阅和目录推送。"""
    if request.headers.get("Origin") != f"{request.scheme}://{request.host}":
        raise web.HTTPForbidden()
    socket = web.WebSocketResponse(heartbeat=20, max_msg_size=4096)
    await socket.prepare(request)
    desktop = Desktop(registry.catalog())

    with registry.changes() as changed:

        async def publish() -> None:
            while True:
                await changed.wait()
                changed.clear()
                desktop.reconcile(registry.catalog())
                await socket.send_json(encode(desktop.snapshot(), multi=multi))

        task = asyncio.create_task(publish())
        try:
            await socket.send_json(encode(desktop.snapshot(), multi=multi))
            async for message in socket:
                if message.type != WSMsgType.TEXT:
                    break
                # 即使目录推送尚未调度，旧命令也不能作用于已撤回的发布。
                desktop.reconcile(registry.catalog())
                receipt = dispatch(desktop, message.data, multi=multi)
                await socket.send_json(encode(desktop.snapshot(), receipt, multi=multi))
        except ConnectionError:
            pass
        finally:
            task.cancel()
            with suppress(asyncio.CancelledError, ConnectionError):
                await task
            await socket.close()
    return socket
