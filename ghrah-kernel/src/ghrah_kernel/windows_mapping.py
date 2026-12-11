# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""Windows 匿名暂存、已摘除路径的只读快照和受管句柄交接。"""

import _winapi
import asyncio
import ctypes
import os
import secrets
import struct
from contextlib import ExitStack, suppress
from ctypes import wintypes
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic

from .windows_pipe import connect_pipe, pipe_address, pipe_listener

_kernel = ctypes.WinDLL("kernel32", use_last_error=True)
_MAP_WRITE, _MAP_READ = 2, 4
_PAGE_READONLY, _PAGE_READWRITE = 2, 4
_GENERIC_READ, _GENERIC_WRITE, _DELETE = 0x80000000, 0x40000000, 0x00010000
_CREATE_NEW, _FILE_ATTRIBUTE_NORMAL = 1, 0x80
_FILE_DISPOSITION_INFO_EX = 21
_FILE_DISPOSITION_DELETE, _FILE_DISPOSITION_POSIX = 1, 2
_INVALID = ctypes.c_void_p(-1).value
_PACKET = struct.Struct("<Q")
_HANDOFF_MS = 2000
_COPY_BLOCK = 1024 * 1024


def _bind(name, result, *parameters):
    function = getattr(_kernel, name)
    function.argtypes, function.restype = parameters, result
    return function


_H, _D, _P, _B = wintypes.HANDLE, wintypes.DWORD, ctypes.c_void_p, wintypes.BOOL
_section = _bind("CreateFileMappingW", _H, _H, _P, _D, _D, _D, wintypes.LPCWSTR)
_map = _bind("MapViewOfFile", _P, _H, _D, _D, _D, ctypes.c_size_t)
_unmap = _bind("UnmapViewOfFile", _B, _P)
_write = _bind("WriteFile", _B, _H, _P, _D, ctypes.POINTER(_D), _P)
_flush = _bind("FlushFileBuffers", _B, _H)
_disposition = _bind("SetFileInformationByHandle", _B, _H, ctypes.c_int, _P, _D)


def _checked(value):
    if not value:
        raise ctypes.WinError(ctypes.get_last_error())
    return value


close_handle = _winapi.CloseHandle


def allocate(capacity: int) -> int:
    """分配仅供生产者填充的匿名暂存对象。"""
    upper, lower = divmod(capacity, 1 << 32)
    return _checked(_section(_INVALID, None, _PAGE_READWRITE, upper, lower, None))


class MappingView:
    """通过缓冲区协议追踪视图与派生切片的生命周期。"""

    def __init__(self, handle: int, length: int, *, write: bool):
        self._pointer = _checked(_map(handle, _MAP_WRITE if write else _MAP_READ, 0, 0, length))
        self._length, self._write, self._exports = length, write, 0

    def __buffer__(self, flags: int) -> memoryview:
        if not self._pointer:
            raise ValueError("映射已经解除")
        if flags & 1 and not self._write:
            raise BufferError("映射只读")
        view = memoryview((ctypes.c_ubyte * self._length).from_address(self._pointer)).cast("B")
        self._exports += 1
        return view if self._write else view.toreadonly()

    def __release_buffer__(self, view: memoryview) -> None:
        self._exports -= 1

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()

    def close(self) -> None:
        """在所有派生视图归还后解除宿主映射。"""
        if self._exports:
            raise BufferError("存在尚未归还的映射视图")
        if self._pointer:
            _checked(_unmap(self._pointer))
            self._pointer = None

    def __del__(self):
        pointer = getattr(self, "_pointer", None)
        if pointer:
            _unmap(pointer)


def _publish(staging: int, length: int) -> int:
    # 用独立后备文件冻结；Provider 仅见匿名暂存 Section，不能保留快照的可写别名。
    published = None
    try:
        with ExitStack() as resources:
            resources.callback(close_handle, staging)
            folder = resources.enter_context(TemporaryDirectory(prefix="ghrah-map-"))
            path = Path(folder) / "snapshot"
            file = _winapi.CreateFile(
                str(path),
                _GENERIC_READ | _GENERIC_WRITE | _DELETE,
                0,
                0,
                _CREATE_NEW,
                _FILE_ATTRIBUTE_NORMAL,
                0,
            )
            resources.callback(close_handle, file)
            # 在写入前注册删除，即使发布进程在复制期间退出也会摘除路径。
            disposition = _D(_FILE_DISPOSITION_DELETE | _FILE_DISPOSITION_POSIX)
            _checked(
                _disposition(
                    file,
                    _FILE_DISPOSITION_INFO_EX,
                    ctypes.byref(disposition),
                    ctypes.sizeof(disposition),
                )
            )
            remaining = max(1, length)
            source = _checked(_map(staging, _MAP_READ, 0, 0, remaining))
            resources.callback(_unmap, source)
            for offset in range(0, remaining, _COPY_BLOCK):
                size = min(_COPY_BLOCK, remaining - offset)
                written = _D()
                _checked(_write(file, source + offset, size, ctypes.byref(written), None))
                if written.value != size:
                    raise OSError("Windows 快照未完整写入")
            _checked(_flush(file))
            published = _checked(_section(file, None, _PAGE_READONLY, 0, 0, None))
        return published
    except BaseException:
        if published is not None:
            close_handle(published)
        raise


async def freeze(handle: int, length: int) -> int:
    """从暂存对象发布一个与旧写入权隔离的只读快照。"""
    process = _winapi.GetCurrentProcess()
    source = _winapi.DuplicateHandle(process, handle, process, _MAP_READ, False, 0)
    work = asyncio.create_task(asyncio.to_thread(_publish, source, length))
    try:
        return await asyncio.shield(work)
    except asyncio.CancelledError:
        with suppress(OSError):
            close_handle(await work)
        raise


def _read_exact(pipe, length, deadline):
    data = bytearray()
    while len(data) < length:
        budget = int((deadline - monotonic()) * 1000)
        if budget <= 0:
            raise TimeoutError("映射交接超时")
        block = pipe.read(length - len(data), timeout=budget)
        if not block:
            raise ConnectionError("映射交接管道提前关闭")
        data.extend(block)
    return data


def _receive(offer):
    deadline = monotonic() + _HANDOFF_MS / 1000
    with connect_pipe(offer["address"]) as pipe:
        if pipe.server_pid() != offer["kernel_pid"]:
            raise PermissionError("映射交接管道不属于当前内核进程")
        pipe.write(bytes.fromhex(offer["token"]), timeout=_HANDOFF_MS)
        return _PACKET.unpack(_read_exact(pipe, _PACKET.size, deadline))[0]


async def receive_handle(offer: dict) -> int:
    """在受信管道领取只属于当前进程的映射句柄。"""
    task = asyncio.create_task(asyncio.to_thread(_receive, offer))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        with suppress(OSError):
            close_handle(await task)
        raise


class Offer:
    def __init__(self):
        self.address = pipe_address()
        self.token = secrets.token_bytes(32)
        self.pipe = pipe_listener(self.address)
        self.task: asyncio.Task | None = None

    def metadata(self):
        return {
            "transport": "windows",
            "address": self.address,
            "token": self.token.hex(),
            "kernel_pid": os.getpid(),
        }

    def arm(self, handle, process, authorize, delivered=None, *, write=False):
        self.task = asyncio.create_task(self._deliver(handle, process, authorize, delivered, write))
        return self.task

    def _handshake(self, pid):
        deadline = monotonic() + _HANDOFF_MS / 1000
        while (budget := int((deadline - monotonic()) * 1000)) > 0:
            self.pipe.accept(timeout=budget)
            if (
                self.pipe.client_pid() == pid
                and _read_exact(self.pipe, len(self.token), deadline) == self.token
            ):
                return True
            self.pipe.disconnect()
        return False

    async def _deliver(self, handle, process, authorize, delivered, write):
        try:
            if not await asyncio.to_thread(self._handshake, process.pid):
                return False
            authorize()
            remote = process.duplicate_mapping(handle, _MAP_WRITE if write else _MAP_READ)
            if delivered is not None:
                delivered()
            await asyncio.to_thread(self.pipe.write, _PACKET.pack(remote), timeout=_HANDOFF_MS)
            return True
        except OSError, TimeoutError, EOFError:
            return False

    def close(self):
        self.pipe.close()
        if self.task is not None and not self.task.done():
            self.task.cancel()
