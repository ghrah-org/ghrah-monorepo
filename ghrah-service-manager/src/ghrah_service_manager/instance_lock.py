# SPDX-License-Identifier: Apache-2.0

"""持有实例本地文件的独占锁。"""

import errno
import os
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path


@contextmanager
def instance_lock(path: Path, conflict: str) -> Iterator[None]:
    """立即取得文件锁，在关闭句柄或进程退出时由系统释放。"""
    with path.open("a+b") as lock:
        try:
            if os.name == "nt":
                import msvcrt

                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            if isinstance(exc, BlockingIOError) or (
                os.name == "nt" and exc.errno in {errno.EACCES, errno.EDEADLK}
            ):
                raise ValueError(conflict) from exc
            raise
        yield
