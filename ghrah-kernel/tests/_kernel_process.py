# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""测试专用子进程入口。未指定受测制品时保留 Python 夹具的启动方式。"""

import asyncio
import hashlib
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path


def digest(path: Path) -> str:
    """按文件内容计算 SHA-256。"""
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


@dataclass(frozen=True)
class KernelTarget:
    """固定测试命令及可执行文件摘要，记录每次实际启动的进程。"""

    binary: Path | None
    sha256: str
    processes: list[dict] = field(default_factory=list)

    def checked_command(self) -> tuple[str, ...]:
        """每次启动前重新检查，含快速拒绝的启动样例。"""
        command = self.command
        if digest(Path(command[0])) != self.sha256:
            raise RuntimeError("测试内核制品与预期摘要不符")
        return command

    @property
    def command(self) -> tuple[str, ...]:
        """原生内核与 Python 模块使用相同的控制参数。"""
        return (str(self.binary),) if self.binary else (sys.executable, "-m", "ghrah_kernel")


_target: ContextVar[KernelTarget | None] = ContextVar("kernel_test_target", default=None)


@contextmanager
def select_target(target: KernelTarget) -> Iterator[None]:
    """仅对本次测试创建的异步任务选择后端。"""
    token = _target.set(target)
    try:
        yield
    finally:
        _target.reset(token)


async def launch_test_kernel(*args: str, **options) -> asyncio.subprocess.Process:
    """在 Linux 对照中同时核对磁盘文件和实际进程映像，失败时先回收。"""
    target = _target.get()
    if target is None:
        return await asyncio.create_subprocess_exec(
            sys.executable, "-m", "ghrah_kernel", "_kernel", *args, **options
        )
    command = target.checked_command()
    expected = Path(command[0]).resolve(strict=True)
    process = await asyncio.create_subprocess_exec(*command, "_kernel", *args, **options)
    try:
        exe = Path(f"/proc/{process.pid}/exe")
        actual = exe.resolve(strict=True)
        fingerprint = digest(exe)
        if actual != expected or fingerprint != target.sha256:
            raise RuntimeError("实际内核映像与受测制品不一致")
        target.processes.append({"pid": process.pid, "exe": str(actual), "sha256": fingerprint})
        return process
    except BaseException:
        if process.returncode is None:
            try:
                process.kill()
            except ProcessLookupError:
                pass
        await process.wait()
        raise
