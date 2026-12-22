"""Core 与 Subject 的跨平台本地排他锁。"""

import errno
import os
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from time import sleep


@contextmanager
def file_lock(path: Path, *, blocking: bool = False, nofollow: bool = False) -> Iterator[None]:
    """独占锁定同一文件，关闭句柄时由内核释放。"""
    if os.name == "nt":
        import msvcrt

        if nofollow:
            from ghrah.legacy.persistence.windows_file import open_lock_file

            handle = open_lock_file(path)
        else:
            handle = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            while True:
                try:
                    msvcrt.locking(handle, msvcrt.LK_NBLCK, 1)
                    break
                except OSError as exc:
                    if exc.errno not in {errno.EACCES, errno.EDEADLK}:
                        raise
                    if not blocking:
                        raise BlockingIOError(exc.errno, exc.strerror, path) from exc
                    sleep(0.05)
            yield
        finally:
            os.close(handle)
        return

    import fcntl

    flags = os.O_WRONLY | os.O_CREAT | (os.O_NOFOLLOW if nofollow else 0)
    handle = os.open(path, flags, 0o600)
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB))
        yield
    finally:
        os.close(handle)
