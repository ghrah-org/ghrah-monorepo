"""受管共享模型网关入口：连接 Kernel 并托管幂等受理与串行执行。"""

from __future__ import annotations

import asyncio
import os

from ghrah_kernel.worker import connect_worker

from .runtime import run_gateway


async def _main() -> None:
    async with connect_worker() as worker:
        await run_gateway(worker)


if __name__ == "__main__":
    os.umask(0o077)
    asyncio.run(_main())
