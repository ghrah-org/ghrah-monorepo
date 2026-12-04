# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""Evolution 任务 worker：扫描持久化任务库并执行待处理任务。

创建任务只写任务记录（``created``）；worker 周期性扫描任务库，领取
``created`` 任务并置为 ``ingesting`` 后执行。进程重启后未领取的任务会被重新
发现；已经领取的孤儿任务由显式恢复逻辑处理。
"""

from __future__ import annotations

import asyncio
import logging
import signal

from ghrah.subject.evolution.service import EvolutionConfig, EvolutionService

__all__ = ["EvolutionWorker", "main"]

logger = logging.getLogger(__name__)


class EvolutionWorker:
    """单进程串行 worker；任务状态以任务库为唯一权威。"""

    def __init__(self, service: EvolutionService, *, interval: float = 1.0) -> None:
        self._service = service
        self._interval = interval
        self._task: asyncio.Task[None] | None = None

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    def start(self) -> None:
        if self.running:
            return
        recovered = self._service.recover_orphans()
        if recovered:
            logger.warning("evolution worker recovered %s orphaned tasks", recovered)
        self._task = asyncio.create_task(self._loop())

    async def stop(self) -> None:
        if self._task is None:
            return
        self._task.cancel()
        try:
            await self._task
        except asyncio.CancelledError:
            pass
        self._task = None

    async def _loop(self) -> None:
        while True:
            try:
                task_id = self._service.claim_next()
                if task_id is None:
                    await asyncio.sleep(self._interval)
                    continue
                logger.info("evolution worker claimed task %s", task_id)
                await self._service.execute_claim(task_id)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("evolution worker loop failed")
                await asyncio.sleep(self._interval)


async def _serve() -> None:
    service = EvolutionService(EvolutionConfig.from_env())
    worker = EvolutionWorker(service)
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    try:
        loop.add_signal_handler(signal.SIGINT, stop.set)
        loop.add_signal_handler(signal.SIGTERM, stop.set)
    except NotImplementedError, AttributeError:
        pass
    worker.start()
    try:
        await stop.wait()
    finally:
        await worker.stop()


def main() -> None:
    """独立 worker 进程入口：``python -m ghrah.subject.evolution.worker``。"""
    logging.basicConfig(level=logging.INFO)
    asyncio.run(_serve())


if __name__ == "__main__":
    main()
