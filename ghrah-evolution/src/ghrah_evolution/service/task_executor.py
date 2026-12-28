# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""任务执行者：拥有进程内任务调度、取消句柄与孤儿恢复。

``EvolutionWorker`` 轮询与 HTTP ``start`` 共用同一条 ``认领 → 执行 → 收尾``
路径；执行者在装配根构造并显式启动/停止。
"""

from __future__ import annotations

import asyncio
import logging
import threading

from ghrah_evolution.core.domain.errors import EvolutionError, TaskNotFoundError
from ghrah_evolution.entity.constants import ACTIVE_STATUSES
from ghrah_evolution.ports.executor import PipelineRunner
from ghrah_evolution.ports.task_repository import TaskRepository
from ghrah_evolution.service.config import EvolutionConfig, now_iso
from ghrah_evolution.service.model_service import ModelCatalogService

__all__ = ["TaskExecutor"]

logger = logging.getLogger(__name__)


class TaskExecutor:
    """单进程任务执行者；任务状态以任务库为唯一权威。"""

    def __init__(
        self,
        *,
        repository: TaskRepository,
        runner: PipelineRunner,
        models: ModelCatalogService,
        config: EvolutionConfig,
        interval: float = 1.0,
    ) -> None:
        self._repository = repository
        self._runner = runner
        self._models = models
        self._config = config
        self._interval = interval
        self._jobs: dict[str, asyncio.Task[None]] = {}
        self._cancel_events: dict[str, threading.Event] = {}
        self._loop_task: asyncio.Task[None] | None = None

    @property
    def running(self) -> bool:
        """轮询循环是否正在运行。"""
        return self._loop_task is not None and not self._loop_task.done()

    def is_running(self, task_id: str) -> bool:
        """该任务是否有尚未结束的作业。"""
        job = self._jobs.get(task_id)
        return job is not None and not job.done()

    def recover_orphans(self) -> int:
        """把上次进程留下的中间状态任务重新放回 queued。"""
        if not self._repository.exists():
            return 0
        recovered = 0
        for task in self._repository.list_tasks():
            if task.status not in ACTIVE_STATUSES:
                continue
            self._repository.update_task(
                task.task_id,
                status="queued",
                started_at=None,
                finished_at=None,
                running_since=None,
                error_code="worker_restarted",
            )
            recovered += 1
        return recovered

    def claim_task(self, task_id: str) -> bool:
        """把 queued 任务原子地置为 ingesting；失败返回 False。"""
        try:
            return self._repository.claim_task(task_id, started_at=now_iso())
        except TaskNotFoundError, ValueError, OSError:
            return False

    def claim_next(self) -> str | None:
        """扫描任务库，返回并领取一个待执行任务。"""
        if not self._repository.exists():
            return None
        queued = self._repository.list_tasks(status="queued")
        for task in queued:
            if self.is_running(task.task_id):
                continue
            if self.claim_task(task.task_id):
                return task.task_id
        return None

    def schedule(self, task_id: str) -> None:
        """为已认领任务创建进程内执行作业（由调用方保证刚 claim 成功）。"""
        asyncio.create_task(self.execute_claim(task_id))

    async def execute_claim(self, task_id: str) -> None:
        """执行已领取任务；登记取消事件并把阻塞流水线放进工作线程。"""
        self._cancel_events[task_id] = threading.Event()
        job = asyncio.create_task(asyncio.to_thread(self._run_sync, task_id))
        self._jobs[task_id] = job
        try:
            await job
        finally:
            self._jobs.pop(task_id, None)
            self._cancel_events.pop(task_id, None)

    def cancel(self, task_id: str) -> bool:
        """请求取消正在执行的任务；没有运行中的作业时返回 False。"""
        event = self._cancel_events.get(task_id)
        job = self._jobs.get(task_id)
        if event is None or job is None or job.done():
            return False
        event.set()
        return True

    def start(self) -> None:
        """恢复孤儿任务并启动轮询循环；重复调用幂等。"""
        if self.running:
            return
        recovered = self.recover_orphans()
        if recovered:
            logger.warning("evolution worker recovered %s orphaned tasks", recovered)
        self._loop_task = asyncio.create_task(self._loop())

    async def stop(self) -> None:
        """停止轮询、通知在跑任务取消并等待作业收尾。"""
        loop_task, self._loop_task = self._loop_task, None
        if loop_task is not None:
            loop_task.cancel()
        # 先置取消信号并取消作业任务，再等待循环退出：循环被取消时 execute_claim
        # 的收尾会弹掉取消事件，若先 await 循环会丢失对在跑任务的取消通知。
        for event in list(self._cancel_events.values()):
            event.set()
        jobs = list(self._jobs.values())
        for job in jobs:
            job.cancel()
        if jobs:
            await asyncio.gather(*jobs, return_exceptions=True)
        if loop_task is not None:
            try:
                await loop_task
            except asyncio.CancelledError:
                pass

    async def _loop(self) -> None:
        while True:
            try:
                task_id = self.claim_next()
                if task_id is None:
                    await asyncio.sleep(self._interval)
                    continue
                logger.info("evolution worker claimed task %s", task_id)
                await self.execute_claim(task_id)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("evolution worker loop failed")
                await asyncio.sleep(self._interval)

    def _run_sync(self, task_id: str) -> None:
        """在工作线程中解析模型端点并运行流水线；异常写回任务行。"""
        cancel_event = self._cancel_events.get(task_id) or threading.Event()
        try:
            stored = self._repository.get_stored_request(task_id)
            endpoint = stored.model_endpoint.strip()
            mode = stored.mode or self._config.mode
            target = self._models.resolve(endpoint or self._models.default_endpoint())
            logger.info(
                "[evolution:%s] run start mode=%s endpoint=%s model=%s",
                task_id,
                mode,
                endpoint or target.model,
                target.model,
            )
            outcome = self._runner.run(task_id, mode=mode, target=target, cancel_event=cancel_event)
            logger.info(
                "[evolution:%s] run finished status=%s decision=%s",
                task_id,
                outcome.status,
                outcome.decision,
            )
        except Exception as exc:  # noqa: BLE001 - 后台任务必须留痕
            logger.exception("[evolution:%s] run failed: %s", task_id, exc)
            cancelled = cancel_event.is_set()
            try:
                self._repository.update_task(
                    task_id,
                    status="rejected" if cancelled else "failed",
                    finished_at=now_iso(),
                    error_code="cancelled" if cancelled else "run_error",
                    error_detail=("任务已取消" if cancelled else f"{type(exc).__name__}: {exc}"),
                )
            except EvolutionError:
                pass
