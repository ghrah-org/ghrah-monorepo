"""受管自进化服务入口：接管 Kernel 连接并同生命周期运行 Provider 与 Worker。"""

from __future__ import annotations

import asyncio
import os

from ghrah_kernel.worker import connect_worker

from .runtime import run_evolution


async def _main() -> None:
    async with connect_worker() as worker:
        await run_evolution(worker)


if __name__ == "__main__":
    os.umask(0o077)
    asyncio.run(_main())
