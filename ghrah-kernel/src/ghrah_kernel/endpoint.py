# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""以同一长度帧提供 asyncio 消息收发与有界发送。"""

import asyncio
import errno
import os
import platform
import socket
import struct
import sys
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Protocol

from .wire import MessageConnection, MessageTooLarge, MessageWire

_SEND_SLOTS = 16
_FRAME_LENGTH = struct.Struct(">I")


class Endpoint(Protocol):
    """提供有界消息收发的端点接口，由宿主接管底层传输。"""

    @property
    def max_bytes(self) -> int:
        """返回消息长度上限。"""
        ...

    async def send(self, data: bytes, *, prepare: Callable[[], bytes] | None = None) -> None:
        """提交完整消息，并在提交前执行可选的最后检查。"""
        ...

    async def receive(self) -> bytes:
        """接收一条完整消息，同一端点只允许一个接收者。"""
        ...

    async def aclose(self) -> None:
        """结束收发并释放底层连接。"""
        ...


type EndpointFactory = Callable[[MessageWire], Endpoint]


def _observe(future: asyncio.Future) -> None:
    if not future.cancelled():
        future.exception()


class _WatchedWrites:
    """内核可为实际写帧安装期限。业务等待退出后仍跟踪底层写入。"""

    write_timeout_handler: Callable[[], None] | None = None
    _close_task: asyncio.Task | None = None

    def _watch(self, future: asyncio.Future) -> None:
        handler = self.write_timeout_handler
        if handler is None:
            return

        def expired():
            if not future.done() and self._close_task is None:
                handler()
                self._begin_close()

        def finished(result):
            timer.cancel()
            if not result.cancelled() and isinstance(result.exception(), OSError):
                self._begin_close()

        timer = asyncio.get_running_loop().call_later(2, expired)
        future.add_done_callback(finished)

    def _begin_close(self) -> None:
        if self._close_task is None:
            # 先同步禁止下一帧，再用双向关闭唤醒收发双方。
            self._close_task = asyncio.create_task(self._finish_close())
            self._close_task.add_done_callback(_observe)

    async def aclose(self) -> None:
        """多方关闭共用同一收尾。"""
        self._begin_close()
        await asyncio.shield(self._close_task)


class AsyncEndpoint(_WatchedWrites):
    def __init__(self, wire: MessageWire):
        self.wire = wire
        self._reader = ThreadPoolExecutor(max_workers=1, thread_name_prefix="lab-recv")
        self._writer = ThreadPoolExecutor(max_workers=1, thread_name_prefix="lab-send")
        self._send_slots = asyncio.Semaphore(_SEND_SLOTS)
        self._send_turn = asyncio.Lock()
        self._receiving: asyncio.Future | None = None
        self._close_task: asyncio.Task | None = None

    @property
    def max_bytes(self) -> int:
        """返回线程式连接的消息长度上限。"""
        return self.wire.max_bytes

    async def send(self, data: bytes, *, prepare: Callable[[], bytes] | None = None) -> None:
        await self._send_slots.acquire()
        try:
            await self._send_turn.acquire()
        except BaseException:
            self._send_slots.release()
            raise
        try:
            if self._close_task is not None:
                raise ConnectionError("端点已关闭")
            # 最终门禁在排队之后运行，与交给发送工作者之间没有 await。
            if prepare is not None:
                data = prepare()
            future = asyncio.get_running_loop().run_in_executor(self._writer, self.wire.send, data)
        except BaseException:
            self._send_turn.release()
            self._send_slots.release()
            raise

        def finished(result: asyncio.Future) -> None:
            self._send_turn.release()
            self._send_slots.release()
            _observe(result)

        self._watch(future)
        future.add_done_callback(finished)
        # 取消业务等待不能截断已经开始的完整消息发送。
        await self._await_io(future)

    async def _await_io[T](self, future: asyncio.Future[T]) -> T:
        try:
            return await asyncio.shield(future)
        except asyncio.CancelledError:
            # 线程池关闭时会取消已提交但还没开始的收发。保留调用任务自身的取消。
            if (
                self._close_task is not None
                and future.cancelled()
                and not asyncio.current_task().cancelling()
            ):
                raise ConnectionError("端点已关闭") from None
            raise

    async def receive(self) -> bytes:
        if self._close_task is not None:
            raise ConnectionError("端点已关闭")
        if self._receiving is not None and not self._receiving.done():
            raise RuntimeError("每个端点只能有一个接收者")
        self._receiving = asyncio.get_running_loop().run_in_executor(
            self._reader, self.wire.receive
        )
        self._receiving.add_done_callback(_observe)
        return await self._await_io(self._receiving)

    async def _finish_close(self) -> None:
        # 先使阻塞的 socket 收发退出，工作者结束后再释放原 FD。
        try:
            self.wire.shutdown()
        except BaseException:
            # 无法唤醒时显式失败，不无限 join 或谎称工作者已经退出。
            self._reader.shutdown(wait=False, cancel_futures=True)
            self._writer.shutdown(wait=False, cancel_futures=True)
            self.wire.close()
            raise
        try:
            await asyncio.gather(
                asyncio.to_thread(self._reader.shutdown, wait=True, cancel_futures=True),
                asyncio.to_thread(self._writer.shutdown, wait=True, cancel_futures=True),
            )
        finally:
            self.wire.close()


class NonblockingEndpoint(_WatchedWrites):
    """持有受管 Unix 流的 socket，序列化完整帧写入与连接关闭。"""

    def __init__(self, wire: MessageConnection):
        fd = os.dup(wire.connection.fileno())
        try:
            sock = socket.socket(fileno=fd)
        except OSError:
            os.close(fd)
            raise
        try:
            if sock.family != socket.AF_UNIX or sock.type != socket.SOCK_STREAM:
                raise ValueError("非阻塞端点需要 Unix 流式套接字")
            sock.setblocking(False)
        except BaseException:
            sock.close()
            raise
        wire.close()
        self.max_bytes = wire.max_bytes
        self._socket = sock
        self._send_slots = asyncio.Semaphore(_SEND_SLOTS)
        self._writer = asyncio.Lock()
        self._sending: asyncio.Task[None] | None = None
        self._receiving: asyncio.Task[bytes] | None = None
        self._close_task: asyncio.Task[None] | None = None

    async def send(self, data: bytes, *, prepare: Callable[[], bytes] | None = None) -> None:
        """在写入就绪时核对授权，提交后即使等待方被取消也写完当前帧。"""
        await self._send_slots.acquire()
        try:
            await self._writer.acquire()
        except BaseException:
            self._send_slots.release()
            raise
        task = asyncio.create_task(self._write_frame(data, prepare))
        self._sending = task
        task.add_done_callback(self._finish_send)
        await asyncio.shield(task)

    async def _write_frame(self, data: bytes, prepare: Callable[[], bytes] | None) -> None:
        if self._close_task is not None:
            raise ConnectionError("端点已关闭")
        # 在获得唯一写入位置后执行门禁，随即开始写入，不再排队。
        if prepare is not None:
            data = prepare()
        if not data:
            raise ValueError("消息不能为空")
        if len(data) > self.max_bytes:
            raise MessageTooLarge("消息超过端点上限")
        frame = _FRAME_LENGTH.pack(len(data)) + data
        self._watch(asyncio.current_task())
        await asyncio.get_running_loop().sock_sendall(self._socket, frame)

    def _finish_send(self, task: asyncio.Task[None]) -> None:
        self._sending = None
        self._writer.release()
        self._send_slots.release()
        _observe(task)

    async def receive(self) -> bytes:
        """接收一条完整消息，每个端点同一时间只有一个接收者。"""
        if self._close_task is not None:
            raise ConnectionError("端点已关闭")
        if self._receiving is not None and not self._receiving.done():
            raise RuntimeError("每个端点只能有一个接收者")
        self._receiving = asyncio.create_task(self._read_frame())
        self._receiving.add_done_callback(_observe)
        return await asyncio.shield(self._receiving)

    async def _read_frame(self) -> bytes:
        (size,) = _FRAME_LENGTH.unpack(await self._read_exactly(_FRAME_LENGTH.size, eof=True))
        if not 1 <= size <= self.max_bytes:
            raise OSError("消息长度非法或超过端点上限")
        return await self._read_exactly(size)

    async def _read_exactly(self, size: int, *, eof: bool = False) -> bytes:
        loop = asyncio.get_running_loop()
        data = bytearray()
        while len(data) < size:
            chunk = await loop.sock_recv(self._socket, size - len(data))
            if not chunk:
                if eof and not data:
                    raise EOFError
                raise OSError("消息被截断")
            data.extend(chunk)
        return bytes(data)

    async def _finish_close(self) -> None:
        tasks = [task for task in (self._sending, self._receiving) if task is not None]
        try:
            try:
                self._socket.shutdown(socket.SHUT_RDWR)
            except OSError as exc:
                if exc.errno != errno.ENOTCONN:
                    for task in tasks:
                        task.cancel()
                    raise
        finally:
            try:
                await asyncio.gather(*tasks, return_exceptions=True)
            finally:
                self._socket.close()


def managed_unix_ipc_default() -> str:
    """返回受管 Unix 流在当前平台的默认端点模式。"""
    if sys.platform == "linux" and platform.machine() == "x86_64":
        return "nonblocking"
    return "threaded"


def unix_endpoint_factory(mode: object, *, setting: str) -> EndpointFactory:
    """解析 Unix 流的端点模式，并校验当前平台是否支持。"""
    if mode == "threaded":
        return AsyncEndpoint
    if mode != "nonblocking":
        raise ValueError(f"{setting} 必须为 threaded 或 nonblocking")
    if sys.platform != "linux":
        raise ValueError(f"{setting}=nonblocking 仅支持 Linux 受管 Unix 流")
    return NonblockingEndpoint
