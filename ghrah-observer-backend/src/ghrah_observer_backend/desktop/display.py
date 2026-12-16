# SPDX-License-Identifier: Apache-2.0
"""逐窗数据通道。仅当前映射持有的随机凭据可订阅，帧和输入不经过结构修订。"""

import asyncio
import json
import struct
from collections.abc import Callable
from dataclasses import dataclass
from secrets import token_hex

from aiohttp import WSMsgType, web


@dataclass(frozen=True, slots=True)
class Input:
    """指针按源图像像素定位，按键按浏览器物理键名传递。"""

    kind: str
    code: int | str = 0
    value: int = 0


type Sink = Callable[[int, Input], None]


def _input(row: list, width: int, height: int) -> Input | None:
    match row:
        case ["release"]:
            return Input("release")
        case ["move", x, y] if type(x) is int and type(y) is int:
            if 0 <= x < width and 0 <= y < height:
                return Input("move", x, y)
        case [op, code, down] if type(down) is int and down in (0, 1):
            if op == "button" and type(code) is int and 0 <= code <= 4:
                return Input(op, code, down)
            if op == "key" and isinstance(code, str) and 0 < len(code) <= 32:
                return Input(op, code, down)
    return None


class Channel:
    """单一映射仅允许一个活动视图，至多一帧在途和一帧待发。"""

    def __init__(self, mapping: int, sink: Sink) -> None:
        self.token = token_hex(16)
        self.mapping = mapping
        self._sink = sink
        self._size = (0, 0)
        self._generation = 0
        self._latest = b""
        self._changed = asyncio.Event()
        self._ready = asyncio.Event()
        self._closed = False
        self._socket: web.WebSocketResponse | None = None

    def resize(self, width: int, height: int) -> None:
        """源尺寸变化时立即废弃旧画面和坐标，等待新画面确认。"""
        if self._size != (width, height):
            if self._generation:
                self._release()
            self._size = width, height
            self._generation += 1
            self._latest = b""
            self._changed.clear()

    def publish(self, width: int, height: int, jpeg: bytes) -> None:
        """覆盖未发出的旧帧。"""
        if self._closed:
            return
        self.resize(width, height)
        self._latest = struct.pack("!IHH", self._generation, width, height) + jpeg
        self._changed.set()

    def _release(self) -> None:
        if self._socket is not None:
            self._sink(self.mapping, Input("release"))

    def close(self) -> None:
        """同步切断输入并唤醒待发任务，禁止撤回后的旧视图继续操作。"""
        self._release()
        self._closed = True
        self._ready.set()
        self._latest = b""
        self._changed.set()

    async def serve(self, ws: web.WebSocketResponse) -> None:
        """首帧解码前禁止输入。重新连接必须重新确认画面。"""
        if self._closed or self._socket is not None:
            await ws.close(code=1008)
            return
        self._socket = ws
        self._sink(self.mapping, Input("pause", value=0))
        if self._latest:
            self._changed.set()
        ready = self._ready
        ready.set()
        sent = acknowledged = 0

        async def send() -> None:
            nonlocal sent
            while True:
                await self._changed.wait()
                if not self._closed:
                    await ready.wait()
                if self._closed:
                    await ws.close()
                    return
                if not self._latest:
                    continue
                ready.clear()
                self._changed.clear()
                sent = self._generation
                try:
                    await ws.send_bytes(self._latest)
                except ConnectionError:
                    await ws.close()
                    return

        async with asyncio.TaskGroup() as tasks:
            sender = tasks.create_task(send())
            try:
                async for msg in ws:
                    if self._closed or msg.type is not WSMsgType.TEXT:
                        break
                    try:
                        row = json.loads(msg.data)
                    except ValueError, RecursionError:
                        break
                    if not isinstance(row, list) or not row or type(row[0]) is not int:
                        break
                    generation, *args = row
                    if args == ["ready"] and generation == sent and not ready.is_set():
                        acknowledged = generation
                        ready.set()
                    elif generation == acknowledged == self._generation and generation > 0:
                        event = _input(args, *self._size)
                        if event is None:
                            break
                        self._sink(self.mapping, event)
            finally:
                sender.cancel()
                if not self._closed:
                    self._release()
                    self._sink(self.mapping, Input("pause", value=1))
                self._socket = None


class Displays:
    """由 Observer 实例持有，凭据只在桌面快照与数据连接首包中传递。"""

    def __init__(self) -> None:
        self._channels: dict[str, Channel] = {}

    def open(self, mapping: int, sink: Sink) -> Channel:
        """为本次窗口映射生成独立访问凭据。"""
        channel = Channel(mapping, sink)
        self._channels[channel.token] = channel
        return channel

    def revoke(self, channel: Channel) -> None:
        """撤回仅影响当前显示通道。"""
        self._channels.pop(channel.token, None)
        channel.close()

    async def serve(self, request: web.Request) -> web.WebSocketResponse:
        """同源校验后通过首包绑定，避免凭据写入 URL 和请求日志。"""
        if request.headers.get("Origin") != f"{request.scheme}://{request.host}":
            raise web.HTTPForbidden()
        ws = web.WebSocketResponse(heartbeat=20, max_msg_size=256, compress=False)
        await ws.prepare(request)
        try:
            message = await ws.receive(timeout=5)
            if message.type is WSMsgType.TEXT and (channel := self._channels.get(message.data)):
                await channel.serve(ws)
            else:
                await ws.close(code=1008)
        except TimeoutError, ConnectionError:
            pass
        finally:
            await ws.close()
        return ws
