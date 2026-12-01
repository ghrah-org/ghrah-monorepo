# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""由单个进程拥有的计数文件。"""

import fcntl
import json
import os
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from tempfile import NamedTemporaryFile

from ghrah_kernel.provider import ProviderFault

MAX_VALUE = 2**53 - 1


class CounterStore:
    """在组件自己的数据目录读写计数。"""

    def __init__(self, directory: Path) -> None:
        self.directory = directory
        self.path = directory / "counter.json"

    @contextmanager
    def own(self) -> Iterator[None]:
        """在实例的完整寿命内保持文件写者独占。"""
        self.directory.mkdir(parents=True, exist_ok=True)
        with (self.directory / "counter.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.read()
            yield

    def read(self) -> int:
        """读取已提交的值，首次装载以零开始。"""
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return 0
        if (
            not isinstance(data, dict)
            or data.keys() != {"schema", "value"}
            or type(data["schema"]) is not int
            or data["schema"] != 1
            or type(data["value"]) is not int
            or not 0 <= data["value"] <= MAX_VALUE
        ):
            raise ValueError("计数文件的 schema 或数值无效")
        return data["value"]

    def increment(self) -> int:
        """原子提交加一，并在持久化完成后返回新值。"""
        value = self.read() + 1
        if value > MAX_VALUE:
            raise ProviderFault("COUNTER_LIMIT", "计数已达到上限", effect="NO_EFFECT")
        temporary = None
        replaced = False
        try:
            with NamedTemporaryFile(
                mode="w", encoding="utf-8", dir=self.directory, prefix=".counter-", delete=False
            ) as stream:
                temporary = Path(stream.name)
                json.dump({"schema": 1, "value": value}, stream)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, self.path)
            replaced = True
            descriptor = os.open(self.directory, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(descriptor)
            finally:
                os.close(descriptor)
        except OSError as exc:
            raise ProviderFault(
                "COUNTER_WRITE_FAILED",
                "计数文件持久化失败",
                effect="UNKNOWN" if replaced else "NO_EFFECT",
            ) from exc
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
        return value
