# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""Linux Shell 的文件边界与无网络执行档案。"""

from __future__ import annotations

import asyncio
import ctypes
import errno
import json
import os
import shutil
import socket
import sys
from contextlib import ExitStack, suppress
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryFile

_RUNTIME = ("/usr", "/bin", "/lib", "/lib64", "/sbin")
_RESERVED = (*_RUNTIME, "/proc", "/dev", "/sys", "/run")
_ENV = {
    "PATH": "/usr/bin:/bin",
    "HOME": "/tmp",
    "TMPDIR": "/tmp",
    "LANG": "C.UTF-8",
    "XDG_CACHE_HOME": "/tmp/.cache",
    "PYTHONPYCACHEPREFIX": "/tmp/pycache",
}


@dataclass(frozen=True, slots=True)
class Mounts:
    """已核验的 Bubblewrap 目录和实际挂载计划。"""

    directory: Path
    read: tuple[Path, ...]
    write: tuple[Path, ...]
    runtime: tuple[tuple[str, str, str], ...]

    @property
    def runtime_read_paths(self) -> list[str]:
        """列出沙箱提供的只读运行环境路径。"""
        return ["/proc", "/dev", *(target for _, _, target in self.runtime)]

    def directory_identities(self) -> dict[Path, tuple[int, int]]:
        """读取审批计划固定的工作目录和授权挂载目录身份。"""
        return {
            path: _identity(path.stat())
            for path in dict.fromkeys((self.directory, *self.read, *self.write))
        }


class MountChangedError(ValueError):
    """沙箱启动前的目录身份已与计划不符。"""


def _identity(info: os.stat_result) -> tuple[int, int]:
    return info.st_dev, info.st_ino


@dataclass(frozen=True, slots=True)
class ShellExecution:
    """进程结果及 Bubblewrap 确认的开始状态。"""

    exit_code: int
    stdout: str
    stderr: str
    started: bool
    timed_out: bool = False


def _overlap(left: Path, right: Path) -> bool:
    return left.is_relative_to(right) or right.is_relative_to(left)


def _mount_roots(
    cwd: str,
    roots: tuple[str, ...],
    excluded: tuple[str, ...],
) -> tuple[Path, list[Path]]:
    directory = Path(cwd)
    if not directory.is_absolute():
        raise ValueError("Linux sandbox requires an absolute working directory")
    directory = directory.resolve(strict=True)
    excluded_paths = [Path(path).expanduser().resolve() for path in excluded]
    if any(
        _overlap(Path(runtime).resolve(), protected)
        for runtime in _RUNTIME
        for protected in excluded_paths
    ):
        raise ValueError("Linux sandbox runtime mount overlaps an excluded path")
    mounts: list[Path] = []
    for root in sorted(set(roots), key=lambda path: (len(Path(path).parts), path)):
        path = Path(root)
        if not path.is_absolute() or path.resolve(strict=True) != path or not path.is_dir():
            raise ValueError("Linux sandbox requires canonical, existing directory roots")
        if Path("/tmp").is_relative_to(path) or any(
            _overlap(path, Path(reserved)) for reserved in _RESERVED
        ):
            raise ValueError("Linux sandbox read root overlaps a reserved mount")
        if any(_overlap(path, protected) for protected in excluded_paths):
            raise ValueError("Linux sandbox read root overlaps an excluded path")
        if not any(path.is_relative_to(parent) for parent in mounts):
            mounts.append(path)
    if not directory.is_dir() or not any(directory.is_relative_to(root) for root in roots):
        raise ValueError("Linux sandbox working directory is outside its read roots")
    return directory, mounts


def prepare_mounts(
    cwd: str, read_roots: tuple[str, ...], write_roots: tuple[str, ...], excluded: tuple[str, ...]
) -> Mounts:
    """计算试算和执行共同使用的最小实际挂载范围。"""
    directory, mounts = _mount_roots(cwd, read_roots, excluded)
    writable: list[Path] = []
    for root in sorted(set(write_roots)):
        path = Path(root)
        if (
            path.resolve(strict=True) != path
            or not path.is_dir()
            or not any(path.is_relative_to(read_root) for read_root in read_roots)
        ):
            raise ValueError("Linux sandbox write root is outside the project read scope")
        if not any(path.is_relative_to(parent) for parent in writable):
            writable.append(path)
    return Mounts(directory, tuple(mounts), tuple(writable), tuple(_runtime_mounts()))


def backend_available() -> bool:
    """检查是否有 Linux Bubblewrap 可执行文件。"""
    return sys.platform == "linux" and shutil.which("bwrap", path=os.defpath) is not None


def _runtime_mounts() -> list[tuple[str, str, str]]:
    mounts: list[str] = []
    for value in _RUNTIME:
        path = Path(value)
        if path.is_symlink():
            mounts.append(("--symlink", os.readlink(path), value))
        elif path.is_dir():
            mounts.append(("--ro-bind", value, value))
    return mounts


class _SeccompArgument(ctypes.Structure):
    """libseccomp 的 struct scmp_arg_cmp。"""

    _fields_ = (
        ("arg", ctypes.c_uint),
        ("op", ctypes.c_int),
        ("datum_a", ctypes.c_uint64),
        ("datum_b", ctypes.c_uint64),
    )


def _export_socket_filter(fd: int) -> None:
    """拒绝新建网络或文件系统 Socket。私有 socketpair 可供事件循环使用。"""
    try:
        seccomp = ctypes.CDLL("libseccomp.so.2")
    except OSError as exc:
        raise RuntimeError("Linux sandbox requires libseccomp.so.2") from exc

    seccomp.seccomp_init.argtypes = (ctypes.c_uint32,)
    seccomp.seccomp_init.restype = ctypes.c_void_p
    seccomp.seccomp_release.argtypes = (ctypes.c_void_p,)
    seccomp.seccomp_release.restype = None
    seccomp.seccomp_syscall_resolve_name.argtypes = (ctypes.c_char_p,)
    seccomp.seccomp_rule_add_array.argtypes = (
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.c_int,
        ctypes.c_uint,
        ctypes.POINTER(_SeccompArgument),
    )
    seccomp.seccomp_export_bpf.argtypes = (ctypes.c_void_p, ctypes.c_int)
    context = seccomp.seccomp_init(0x7FFF0000)  # SCMP_ACT_ALLOW
    if not context:
        raise RuntimeError("Linux sandbox could not allocate its seccomp filter")
    try:
        deny = 0x00050000 | errno.EPERM  # SCMP_ACT_ERRNO(EPERM)
        for syscall, comparison in (
            (b"socket", None),
            (b"io_uring_setup", None),
            (b"socketpair", _SeccompArgument(0, 1, socket.AF_UNIX, 0)),  # SCMP_CMP_NE
            # DGRAM 连接对可用 sendto 指向宿主上已有的路径套接字。
            (b"socketpair", _SeccompArgument(1, 7, 0xF, socket.SOCK_DGRAM)),  # SCMP_CMP_MASKED_EQ
        ):
            number = seccomp.seccomp_syscall_resolve_name(syscall)
            count = int(comparison is not None)
            if (
                number < 0
                or seccomp.seccomp_rule_add_array(context, deny, number, count, comparison) != 0
            ):
                raise RuntimeError(f"Linux sandbox could not restrict {syscall.decode()}")
        if seccomp.seccomp_export_bpf(context, fd) != 0:
            raise RuntimeError("Linux sandbox could not export its seccomp filter")
    finally:
        seccomp.seccomp_release(context)


async def _read_output(stream: asyncio.StreamReader, limit: int) -> str:
    output = bytearray()
    truncated = False
    while chunk := await stream.read(65536):
        remaining = limit - len(output)
        output.extend(chunk[:remaining])
        truncated |= len(chunk) > remaining
    text = output.decode("utf-8", errors="replace")
    if truncated:
        text += f"\n[truncated at {limit} bytes]"
    return text


async def execute_linux_shell(
    command: str,
    mounts: Mounts,
    *,
    timeout: float,
    max_output_bytes: int,
    expected_dirs: dict[Path, tuple[int, int]] | None = None,
    private_directories: tuple[Path, ...] = (),
) -> ShellExecution:
    """按调用创建 Bubblewrap 沙箱，在其中执行完整 Shell 文本。"""
    bwrap = shutil.which("bwrap", path=os.defpath) if sys.platform == "linux" else None
    if bwrap is None:
        raise RuntimeError("Linux sandbox requires Bubblewrap on the system PATH")

    with ExitStack() as stack:
        status = stack.enter_context(TemporaryFile())
        seccomp = stack.enter_context(TemporaryFile())
        _export_socket_filter(seccomp.fileno())
        seccomp.seek(0)
        argv = [
            bwrap,
            "--unshare-user",
            "--disable-userns",
            "--unshare-pid",
            "--unshare-ipc",
            "--unshare-net",
            "--unshare-uts",
            "--new-session",
            "--die-with-parent",
            "--cap-drop",
            "ALL",
            "--json-status-fd",
            str(status.fileno()),
            "--seccomp",
            str(seccomp.fileno()),
            "--clearenv",
            "--proc",
            "/proc",
            "--remount-ro",
            "/proc",
            "--dev",
            "/dev",
            "--remount-ro",
            "/dev",
            "--perms",
            "01777",
            "--size",
            str(256 * 1024 * 1024),
            "--tmpfs",
            "/tmp",
            *(argument for entry in mounts.runtime for argument in entry),
        ]
        fds = [status.fileno(), seccomp.fileno()]
        # 先挂只读父目录，再给已获授的子树单独挂载可写绑定。
        for mount_option, root in (
            *(("--ro-bind-fd", path) for path in mounts.read),
            *(("--bind-fd", path) for path in mounts.write),
        ):
            fd = os.open(root, os.O_PATH | os.O_DIRECTORY | os.O_NOFOLLOW)
            stack.callback(os.close, fd)
            if os.readlink(f"/proc/self/fd/{fd}") != str(root) or (
                expected_dirs is not None and _identity(os.fstat(fd)) != expected_dirs[root]
            ):
                raise MountChangedError(
                    "Linux sandbox mount root changed before it could be mounted"
                )
            fds.append(fd)
            argv.extend((mount_option, str(fd), str(root)))
        for directory in private_directories:
            if directory.resolve(strict=True) != directory or not any(
                directory.is_relative_to(root) for root in mounts.read
            ):
                raise ValueError("Linux sandbox private directory must be inside a read mount")
            argv.extend(("--tmpfs", str(directory)))
        for key, value in _ENV.items():
            argv.extend(("--setenv", key, value))
        argv.extend(
            ("--remount-ro", "/", "--chdir", str(mounts.directory), "--", "/bin/sh", "-c", command)
        )
        if expected_dirs is not None and mounts.directory_identities() != expected_dirs:
            raise MountChangedError("Linux sandbox directory changed before launch")
        launch = asyncio.create_task(
            asyncio.create_subprocess_exec(
                *argv,
                env={"PATH": _ENV["PATH"]},
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                pass_fds=tuple(fds),
            )
        )
        try:
            process = await asyncio.shield(launch)
        except asyncio.CancelledError:
            process = await launch
            with suppress(ProcessLookupError):
                process.kill()
            await process.communicate()
            raise
        assert process.stdout is not None and process.stderr is not None
        stdout_task = asyncio.create_task(_read_output(process.stdout, max_output_bytes))
        stderr_task = asyncio.create_task(_read_output(process.stderr, max_output_bytes))
        try:
            async with asyncio.timeout(timeout):
                exit_code = await process.wait()
                stdout, stderr = await asyncio.gather(stdout_task, stderr_task)
        except (TimeoutError, asyncio.CancelledError) as exc:
            with suppress(ProcessLookupError):
                process.kill()
            await process.wait()
            await asyncio.gather(stdout_task, stderr_task, return_exceptions=True)
            if isinstance(exc, asyncio.CancelledError):
                raise
            status.seek(0)
            started = any("child-pid" in json.loads(line) for line in status)
            return ShellExecution(-1, "", f"Command timed out after {timeout}s", started, True)

        status.seek(0)
        started = any("exit-code" in json.loads(line) for line in status)
        return ShellExecution(exit_code, stdout, stderr, started)
