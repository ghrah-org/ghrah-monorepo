# SPDX-License-Identifier: Apache-2.0

"""仅本机可连接的 Windows 重叠字节管道。"""

from __future__ import annotations

import _winapi
import ctypes
import struct
import threading
from ctypes import wintypes
from time import monotonic
from uuid import uuid4

from .wire import MAX_MESSAGE_BYTES, MessageTooLarge

_kernel = ctypes.WinDLL("kernel32", use_last_error=True)
_security = ctypes.WinDLL("advapi32", use_last_error=True)
_LOCAL_PIPE = "\\\\.\\pipe\\ghrah-"
_CLIENT_ACCESS = 0x0012019B
_OVERLAPPED = 0x40000000
_FIRST_INSTANCE = 0x00080000
_REJECT_REMOTE = 8
_BROKEN = {109, 232, 233}
_CANCELLED = 995
_LENGTH = struct.Struct(">I")


def _bind(library, name, result, *arguments):
    function = getattr(library, name)
    function.restype = result
    function.argtypes = arguments
    return function


class _SecurityAttributes(ctypes.Structure):
    _fields_ = [
        ("size", wintypes.DWORD),
        ("descriptor", wintypes.LPVOID),
        ("inherit", wintypes.BOOL),
    ]


_BOOLEAN = wintypes.BOOL
_DWORD = wintypes.DWORD
_HANDLE = wintypes.HANDLE
_POINTER = wintypes.LPVOID
_STRING = wintypes.LPCWSTR
_open_token = _bind(_security, "OpenProcessToken", _BOOLEAN, _HANDLE, _DWORD, _POINTER)
_token_info = _bind(
    _security, "GetTokenInformation", _BOOLEAN, _HANDLE, _DWORD, _POINTER, _DWORD, _POINTER
)
_sid_string = _bind(_security, "ConvertSidToStringSidW", _BOOLEAN, _POINTER, _POINTER)
_sddl = _bind(
    _security,
    "ConvertStringSecurityDescriptorToSecurityDescriptorW",
    _BOOLEAN,
    _STRING,
    _DWORD,
    _POINTER,
    _POINTER,
)
_local_free = _bind(_kernel, "LocalFree", _POINTER, _POINTER)
_create_pipe = _bind(
    _kernel,
    "CreateNamedPipeW",
    _HANDLE,
    _STRING,
    _DWORD,
    _DWORD,
    _DWORD,
    _DWORD,
    _DWORD,
    _DWORD,
    ctypes.POINTER(_SecurityAttributes),
)
_disconnect = _bind(_kernel, "DisconnectNamedPipe", _BOOLEAN, _HANDLE)
_client_pid = _bind(_kernel, "GetNamedPipeClientProcessId", _BOOLEAN, _HANDLE, _POINTER)
_server_pid = _bind(_kernel, "GetNamedPipeServerProcessId", _BOOLEAN, _HANDLE, _POINTER)


def _check(value):
    if not value or value == ctypes.c_void_p(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    return value


def _user_sid() -> str:
    token, size, sid = _HANDLE(), _DWORD(), wintypes.LPWSTR()
    _check(_open_token(_winapi.GetCurrentProcess(), 8, ctypes.byref(token)))
    try:
        _token_info(token, 1, None, 0, ctypes.byref(size))
        buffer = ctypes.create_string_buffer(size.value)
        _check(_token_info(token, 1, buffer, size, ctypes.byref(size)))
        user = ctypes.cast(buffer, ctypes.POINTER(_POINTER))[0]
        _check(_sid_string(user, ctypes.byref(sid)))
        try:
            return sid.value
        finally:
            _local_free(ctypes.cast(sid, _POINTER))
    finally:
        _winapi.CloseHandle(token.value)


def pipe_address() -> str:
    """分配一个本次启动独用的本地管道地址。"""
    return f"{_LOCAL_PIPE}{uuid4().hex}"


def _validate(address: str) -> None:
    name = address.removeprefix(_LOCAL_PIPE)
    if address == name or len(name) != 32 or any(c not in "0123456789abcdef" for c in name):
        raise ValueError("无效的本地 ghrah 命名管道地址")


def pipe_listener(address: str) -> WindowsPipe:
    """为当前用户创建唯一服务端实例，并拒绝 SMB 客户端。"""
    _validate(address)
    descriptor = _POINTER()
    # 用户可收发，但没有 FILE_CREATE_PIPE_INSTANCE。服务端首次创建时取得双工句柄。
    acl = f"D:P(A;;GA;;;SY)(A;;0x{_CLIENT_ACCESS:08x};;;{_user_sid()})"
    _check(_sddl(acl, 1, ctypes.byref(descriptor), None))
    try:
        attributes = _SecurityAttributes(ctypes.sizeof(_SecurityAttributes), descriptor, False)
        handle = _check(
            _create_pipe(
                address,
                3 | _OVERLAPPED | _FIRST_INSTANCE,
                _REJECT_REMOTE,
                1,
                65536,
                65536,
                0,
                ctypes.byref(attributes),
            )
        )
    finally:
        _local_free(descriptor)
    return WindowsPipe(handle)


def connect_pipe(address: str, *, overlapped: bool = True) -> WindowsPipe:
    """以最小客户端权限打开本机命名管道。"""
    _validate(address)
    handle = _winapi.CreateFile(
        address, _CLIENT_ACCESS, 0, 0, _winapi.OPEN_EXISTING, _OVERLAPPED if overlapped else 0, 0
    )
    return WindowsPipe(handle)


def read_line(pipe: WindowsPipe, limit: int, timeout: int) -> bytes:
    """在同一截止时间内读取一行有界管理消息。"""
    deadline = monotonic() + timeout / 1000
    data = bytearray()
    while len(data) < limit:
        remaining = int((deadline - monotonic()) * 1000)
        if remaining <= 0:
            raise TimeoutError("管道消息读取超时")
        part = pipe.read(min(4096, limit - len(data)), timeout=remaining)
        if not part:
            raise EOFError("管理管道提前关闭")
        data.extend(part)
        if b"\n" in part:
            return bytes(data).split(b"\n", 1)[0]
    raise ValueError("管理协议消息超过长度上限")


def request_line(address: str, payload: bytes, *, timeout: int = 3000) -> bytes:
    """通过受限管道提交一行并读取一行回执。"""
    deadline = monotonic() + timeout / 1000

    def remaining() -> int:
        budget = int((deadline - monotonic()) * 1000)
        if budget <= 0:
            raise TimeoutError("管理管道请求超时")
        return budget

    while True:
        try:
            pipe = connect_pipe(address)
            break
        except OSError as exc:
            if exc.winerror != 231:  # ERROR_PIPE_BUSY
                raise
            _winapi.WaitNamedPipe(address, remaining())
    with pipe:
        pipe.write(payload, timeout=remaining())
        return read_line(pipe, 1024 * 1024, remaining())


class WindowsPipe:
    """持有管道句柄，关闭时先取消并收齐挂起的 I/O。"""

    def __init__(self, handle: int) -> None:
        self.handle = handle
        self._condition = threading.Condition()
        self._pending = set()
        self._closing = False
        self._closed = False

    def __enter__(self):
        return self

    def __exit__(self, *_exception):
        self.close()

    def _complete(self, start, timeout: int | None = None):
        with self._condition:
            if self._closing:
                raise ConnectionError("管道正在关闭")
            operation = start()
            self._pending.add(operation)
        try:
            if timeout is not None:
                if _winapi.WaitForSingleObject(operation.event, timeout) == _winapi.WAIT_TIMEOUT:
                    operation.cancel()
                    operation.GetOverlappedResult(True)
                    raise TimeoutError("命名管道 I/O 超时")
            count, error = operation.GetOverlappedResult(True)
            if error in _BROKEN:
                raise EOFError
            if error == _CANCELLED:
                raise ConnectionError("命名管道 I/O 已取消")
            if error:
                raise ctypes.WinError(error)
            return operation, count
        finally:
            with self._condition:
                self._pending.remove(operation)
                self._condition.notify_all()

    def accept(self, *, timeout: int | None = None) -> None:
        """等待已创建实例接纳客户端。"""
        self._complete(lambda: _winapi.ConnectNamedPipe(self.handle, overlapped=True), timeout)

    def client_pid(self) -> int:
        """读取实际打开服务端管道的本机进程标识。"""
        pid = _DWORD()
        _check(_client_pid(self.handle, ctypes.byref(pid)))
        return pid.value

    def server_pid(self) -> int:
        """读取命名管道的实际服务端进程标识。"""
        pid = _DWORD()
        _check(_server_pid(self.handle, ctypes.byref(pid)))
        return pid.value

    def disconnect(self) -> None:
        """结束当前连接，保留服务端句柄供下一次接纳。"""
        if not _disconnect(self.handle) and ctypes.get_last_error() not in _BROKEN:
            raise ctypes.WinError(ctypes.get_last_error())

    def read(self, size: int, *, timeout: int | None = None) -> bytes:
        """读取至多 size 字节，管道结束时返回空字节串。"""
        try:
            operation, _ = self._complete(
                lambda: _winapi.ReadFile(self.handle, size, overlapped=True)[0], timeout
            )
        except EOFError:
            return b""
        except OSError as exc:
            if getattr(exc, "winerror", None) in _BROKEN:
                return b""
            raise
        return operation.getbuffer()

    def write(self, data: bytes, *, timeout: int | None = None) -> None:
        """将字节串完整提交给当前管道实例。"""
        try:
            _, count = self._complete(
                lambda: _winapi.WriteFile(self.handle, data, overlapped=True)[0], timeout
            )
        except EOFError as exc:
            raise BrokenPipeError("命名管道对端已关闭") from exc
        if count != len(data):
            raise ConnectionError("命名管道写入未完整提交")

    def shutdown(self) -> None:
        """拒绝后续 I/O，并唤醒正在等待的读取、写入或接纳。"""
        with self._condition:
            self._closing = True
            for operation in self._pending:
                operation.cancel()

    def close(self) -> None:
        """等待已取消的操作完成并释放句柄。"""
        with self._condition:
            if self._closed:
                return
            self.shutdown()
            self._condition.wait_for(lambda: not self._pending)
            if not self._closed:
                _winapi.CloseHandle(self.handle)
                self._closed = True


class PipeMessages:
    """在 Windows 字节管道上收发 E1 长度帧。"""

    def __init__(self, pipe: WindowsPipe) -> None:
        self.pipe = pipe
        self.max_bytes = MAX_MESSAGE_BYTES

    def _read_exactly(self, length: int) -> bytes:
        data = bytearray()
        while len(data) < length:
            part = self.pipe.read(length - len(data))
            if not part:
                raise EOFError("命名管道已关闭或帧已截断")
            data += part
        return bytes(data)

    def send(self, data: bytes) -> None:
        """完整写入一条长度帧。"""
        if not 0 < len(data) <= self.max_bytes:
            raise MessageTooLarge("消息长度超出 E1 边界")
        self.pipe.write(_LENGTH.pack(len(data)) + data)

    def receive(self) -> bytes:
        """读取并校验一条长度帧。"""
        (size,) = _LENGTH.unpack(self._read_exactly(_LENGTH.size))
        if not 0 < size <= self.max_bytes:
            raise OSError("无效的 E1 消息长度")
        return self._read_exactly(size)

    def shutdown(self) -> None:
        """唤醒端点的读写工作者。"""
        self.pipe.shutdown()

    def close(self) -> None:
        """关闭已接管的管道句柄。"""
        self.pipe.close()
