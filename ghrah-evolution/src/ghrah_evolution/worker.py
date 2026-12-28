# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""Evolution 独立后台执行进程入口：``python -m ghrah_evolution.worker``。

这里只做信号与运行时生命周期包装；后台任务由装配根拥有的执行者承担。
"""

from __future__ import annotations

import asyncio
import logging
import signal

from ghrah_evolution.bootstrap import build_runtime
from ghrah_evolution.service.config import EvolutionConfig

__all__ = ["main"]

logger = logging.getLogger(__name__)


async def _serve() -> None:
    runtime = build_runtime(EvolutionConfig.from_env())
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    try:
        loop.add_signal_handler(signal.SIGINT, stop.set)
        loop.add_signal_handler(signal.SIGTERM, stop.set)
    except NotImplementedError, AttributeError:
        pass
    runtime.start()
    try:
        await stop.wait()
    finally:
        await runtime.aclose()


def main() -> None:
    """独立 worker 进程入口。"""
    logging.basicConfig(level=logging.INFO)
    asyncio.run(_serve())


if __name__ == "__main__":
    main()
