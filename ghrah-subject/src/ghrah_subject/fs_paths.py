"""文件能力的目录句柄、受限路径和原子写入。"""

import os
import stat
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import BinaryIO
from uuid import uuid4

from ghrah.legacy.errors import CoreError

MAX_FILE_BYTES = 1_048_576
DIRECTORY = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)


def parts(root: Path, path: str, *, file: bool = False) -> tuple[str, ...]:
    """将声明路径裁定为根内的相对路径。"""
    if not path or "\x00" in path:
        raise CoreError("INVALID_ARGUMENT", "文件路径无效")
    target = Path(path)
    if target.is_absolute():
        if not target.is_relative_to(root):
            raise CoreError("ACCESS_DENIED", "路径超出文件授权范围")
        target = target.relative_to(root)
    if ".." in target.parts or (file and not target.parts):
        raise CoreError("ACCESS_DENIED", "路径超出文件授权范围")
    return target.parts


@contextmanager
def directory(root: Path, path: tuple[str, ...], *, create: bool = False) -> Iterator[int]:
    """逐段持有目录句柄，拒绝符号链接。"""
    if os.name == "nt":
        raise CoreError("SANDBOX_UNAVAILABLE", "当前平台未接通受限文件操作")
    fd = os.open(root.anchor, DIRECTORY)
    try:
        for segment in root.parts[1:]:
            new_fd = os.open(segment, DIRECTORY, dir_fd=fd)
            os.close(fd)
            fd = new_fd
        for segment in path:
            if create:
                try:
                    os.mkdir(segment, dir_fd=fd)
                except FileExistsError:
                    pass
            new_fd = os.open(segment, DIRECTORY, dir_fd=fd)
            os.close(fd)
            fd = new_fd
        yield fd
    finally:
        os.close(fd)


def regular(fd: int, name: str, *, missing_ok: bool = False) -> os.stat_result | None:
    """检查目录项是普通文件，存在的链接和设备均拒绝。"""
    try:
        info = os.stat(name, dir_fd=fd, follow_symlinks=False)
    except FileNotFoundError:
        if missing_ok:
            return None
        raise
    if not stat.S_ISREG(info.st_mode):
        raise CoreError("ACCESS_DENIED", "文件操作只接受普通文件")
    return info


@contextmanager
def open_regular(fd: int, name: str) -> Iterator[BinaryIO]:
    """相对固定目录打开普通文件并校验实际打开的句柄。"""
    with os.fdopen(
        os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd), "rb"
    ) as source:
        if not stat.S_ISREG(os.fstat(source.fileno()).st_mode):
            raise CoreError("ACCESS_DENIED", "文件操作只接受普通文件")
        yield source


def read(fd: int, name: str) -> bytes:
    """为整文件操作读取有界内容。"""
    with open_regular(fd, name) as source:
        value = source.read(MAX_FILE_BYTES + 1)
    if len(value) > MAX_FILE_BYTES:
        raise CoreError("TOOL_PAYLOAD_TOO_LARGE", "文件超过读取上限")
    return value


def write(
    fd: int,
    name: str,
    value: bytes,
    *,
    guard: Callable[[os.stat_result | None], None] | None = None,
) -> None:
    """完整写入同目录临时文件，再替换目标。"""
    previous = regular(fd, name, missing_ok=True)
    if guard is not None:
        guard(previous)
    temp = f".ghrah-{uuid4().hex}"
    mode = stat.S_IMODE(previous.st_mode) & 0o777 if previous else 0o600
    handle = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode, dir_fd=fd)
    try:
        with os.fdopen(handle, "wb") as output:
            output.write(value)
        if guard is not None:
            guard(regular(fd, name, missing_ok=True))
        if guard is not None and previous is None:
            try:
                os.link(temp, name, src_dir_fd=fd, dst_dir_fd=fd, follow_symlinks=False)
            except FileExistsError as exc:
                raise CoreError("WORKSPACE_PLAN_CHANGED", "目标文件已出现") from exc
        else:
            os.replace(temp, name, src_dir_fd=fd, dst_dir_fd=fd)
    finally:
        try:
            os.unlink(temp, dir_fd=fd)
        except FileNotFoundError:
            pass
