# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""Linux 共享映射的 memfd 和一次性 FD 交接。"""

import asyncio
import fcntl
import os
import secrets
import socket

from .mapping import offer_descriptor

# Linux fcntl UAPI，Python 的构建头可能没有这些常量。
_F_ADD_SEALS = 1033
_FIXED_SIZE = 0x0006
_FREEZE = 0x0009


def allocate(capacity: int) -> int:
    """创建定长的暂存对象。"""
    fd = os.memfd_create("ghrah-map", os.MFD_CLOEXEC | os.MFD_ALLOW_SEALING)
    try:
        os.ftruncate(fd, capacity)
        fcntl.fcntl(fd, _F_ADD_SEALS, _FIXED_SIZE)
    except BaseException:
        os.close(fd)
        raise
    return fd


async def freeze(fd: int, length: int) -> int:
    """封印原对象。"""
    fcntl.fcntl(fd, _F_ADD_SEALS, _FREEZE)
    return fd


close_handle = os.close


class Lease:
    """跟踪交付的文件描述及其 dup、继承和映射引用。"""

    def __init__(self, fd: int) -> None:
        self.path = f"/proc/self/fd/{fd}"
        self.observer = os.open(self.path, os.O_RDONLY | os.O_CLOEXEC)
        self.sending: int | None = None

    def prepare(self, *, write: bool) -> int:
        """创建独立的带锁文件描述供当前阶段交付。"""
        fd = os.open(self.path, (os.O_RDWR if write else os.O_RDONLY) | os.O_CLOEXEC)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BaseException:
            os.close(fd)
            raise
        self.sending = fd
        return fd

    def stop_sending(self) -> None:
        """宿主已交付或撤回后关闭内核的发送引用。"""
        if self.sending is not None:
            os.close(self.sending)
            self.sending = None

    def released(self) -> bool:
        """从独立文件描述探测交付租约是否已解除。"""
        try:
            fcntl.flock(self.observer, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return False
        fcntl.flock(self.observer, fcntl.LOCK_UN)
        return True

    def close(self) -> None:
        """关闭内核自己的观察引用。"""
        self.stop_sending()
        os.close(self.observer)


class Offer:
    def __init__(self):
        self.address = f"ghrah-map-{secrets.token_hex(16)}"
        self.token = secrets.token_bytes(32)
        self.socket = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.task: asyncio.Task | None = None
        try:
            self.socket.setblocking(False)
            self.socket.bind("\0" + self.address)
            self.socket.listen(4)
        except BaseException:
            self.socket.close()
            raise

    def metadata(self):
        return {"address": self.address, "token": self.token.hex(), "kernel_pid": os.getpid()}

    def arm(self, fd, process, authorize, delivered=None, *, write=False):
        self.task = asyncio.create_task(
            offer_descriptor(
                self.socket, self.token, fd, process.pid if process else None, authorize, delivered
            )
        )
        return self.task

    def close(self):
        self.socket.close()
        if self.task is not None and not self.task.done():
            self.task.cancel()
