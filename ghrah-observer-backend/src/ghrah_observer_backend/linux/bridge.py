# SPDX-License-Identifier: Apache-2.0
"""将本地显示桥的窗口编号转换为桌面会话中的映射代次。"""

import asyncio
import logging
import struct
from pathlib import Path

from ..desktop.adapter import NativePort
from ..desktop.display import Input
from ..desktop.native import Operation, Reply, RequestState, Signal, WindowEvent
from . import x11

_HEADER = struct.Struct("!IHHHH")
_OPEN, _FRAME, _GONE, _RAISE = range(1, 5)


class Bridge:
    """每次启动独占一个显示桥，窗口事实和帧按同一条字节流的顺序消费。"""

    def __init__(self, port: NativePort, writer: asyncio.StreamWriter) -> None:
        self._port = port
        self._writer = writer
        self._sequence = 0
        self._windows: dict[int, tuple[int, int, int]] = {}
        self._closing: dict[int, asyncio.Task[None]] = {}
        self.started = False
        port.enable_display(self._input)

    def _key(self, mapping: int) -> int | None:
        return next((k for k, (number, _, _) in self._windows.items() if number == mapping), None)

    def _input(self, mapping: int, event: Input) -> None:
        key = self._key(mapping)
        if key is None or self._writer.is_closing():
            return
        if self._writer.transport.get_write_buffer_size() > 65536:
            # 避免堵塞后回放过期输入或漏掉松键。
            self._writer.close()
            return
        self._writer.write(x11.packet(key, event))

    async def _expire(self, request: str) -> None:
        await asyncio.sleep(8)
        await self._port.report(Reply(request, RequestState.UNKNOWN))

    async def requests(self) -> None:
        """关窗只送 WM_DELETE，显式退出则结束本次临时会话。"""
        while intent := await self._port.receive():
            if intent.mapping is None:
                return
            key = self._key(intent.mapping)
            if key is None:
                continue
            self._writer.write(struct.pack("!HBHH", key, 5, 0, 0))
            await self._writer.drain()
            self._closing[key] = asyncio.create_task(self._expire(intent.request))

    async def _packet(self, key: int, width: int, height: int, kind: int, data: bytes) -> None:
        window = self._windows.get(key)
        if kind == _FRAME:
            if not window or window[1:] != (width, height):
                raise ValueError("未知映射或画面尺寸不匹配")
            if not data.startswith(b"\xff\xd8") or not data.endswith(b"\xff\xd9"):
                raise ValueError("原生窗口帧损坏")
            self._port.frame(window[0], width, height, data)
            return
        self._sequence += 1
        mapping = window[0] if window else self._sequence
        title = ""
        if kind == _OPEN:
            if not self.started:
                await self._port.report(Signal.STARTED)
                self.started = True
            op = Operation.RENAME if window else Operation.MAP
            self._windows[key] = (mapping, width, height)
            if window:
                self._port.resize(mapping, width, height)
            title = data.decode("utf-8", "replace")
        elif window and kind == _GONE:
            op = Operation.WITHDRAW
            del self._windows[key]
            if timer := self._closing.pop(key, None):
                timer.cancel()
        elif window and kind == _RAISE:
            op = Operation.RAISE
        else:
            raise ValueError("无效的显示桥事件")
        await self._port.report(WindowEvent(self._sequence, op, mapping, title))

    async def read(self, reader: asyncio.StreamReader) -> None:
        """先核对帧头和载荷上限，再分配载荷。"""
        async with asyncio.timeout(45) as startup:
            while True:
                try:
                    header = await reader.readexactly(_HEADER.size)
                except asyncio.IncompleteReadError as error:
                    if error.partial:
                        raise
                    return
                size, key, width, height, kind = _HEADER.unpack(header)
                if not key or not 0 < width <= 1280 or not 0 < height <= 800:
                    raise ValueError("异常窗口尺寸或编号")
                limit = {_OPEN: 256, _FRAME: 4194304, _GONE: 0, _RAISE: 0}.get(kind, -1)
                if size > limit:
                    raise ValueError("异常显示包长度或类型")
                await self._packet(key, width, height, kind, await reader.readexactly(size))
                if kind == _FRAME and startup.when() is not None:
                    startup.reschedule(None)

    async def cancel_timers(self) -> None:
        """清理尚未确认的关窗计时器。"""
        for task in self._closing.values():
            task.cancel()
        await asyncio.gather(*self._closing.values(), return_exceptions=True)


async def run(port: NativePort, executable: Path, xvfb: Path, program: tuple[str, ...]) -> None:
    """程序、显示桥和临时文件共同结束，等待实际退出后报告结果。"""
    process = await x11.spawn(executable, xvfb, program)
    assert process.stdin and process.stdout
    bridge = Bridge(port, process.stdin)
    tasks = {
        asyncio.create_task(bridge.read(process.stdout)),
        asyncio.create_task(bridge.requests()),
    }
    try:
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in done:
            task.result()
    except ValueError, OSError, asyncio.IncompleteReadError:
        logging.exception("私有显示会话中断")
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await bridge.cancel_timers()
        await x11.stop(process)
    await port.report(Signal.EXITED if bridge.started else Signal.START_FAILED)
