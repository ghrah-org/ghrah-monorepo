"""受限 Windows 文件句柄。"""

import _winapi
import ctypes
import msvcrt
import os
from ctypes import wintypes
from pathlib import Path

_kernel = ctypes.WinDLL("kernel32", use_last_error=True)
_attributes = _kernel.GetFileInformationByHandleEx
_attributes.argtypes = [wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD]
_attributes.restype = wintypes.BOOL
_OPEN_REPARSE_POINT = 0x00200000
_BACKUP_SEMANTICS = 0x02000000
_REPARSE_POINT = 0x400
_DIRECTORY = 0x10
_SHARE_READ_WRITE = 0x3
_OPEN_ALWAYS = 4


def attributes(handle: int) -> int:
    """读取实际打开对象的文件属性。"""
    value = (wintypes.DWORD * 2)()
    if not _attributes(handle, 9, ctypes.byref(value), ctypes.sizeof(value)):
        raise ctypes.WinError(ctypes.get_last_error())
    return value[0]


def open_lock_file(path: Path) -> int:
    """打开普通锁文件，拒绝符号链接和其他重解析点。"""
    handle = _winapi.CreateFile(
        str(path),
        _winapi.GENERIC_READ | _winapi.GENERIC_WRITE,
        _SHARE_READ_WRITE,
        0,
        _OPEN_ALWAYS,
        _OPEN_REPARSE_POINT | _BACKUP_SEMANTICS,
        0,
    )
    try:
        if attributes(handle) & (_REPARSE_POINT | _DIRECTORY):
            raise OSError("锁文件须为普通文件")
        return msvcrt.open_osfhandle(handle, os.O_RDWR | os.O_BINARY)
    except BaseException:
        _winapi.CloseHandle(handle)
        raise
