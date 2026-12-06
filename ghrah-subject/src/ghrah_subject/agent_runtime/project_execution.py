"""在 Core 运行实例的生存期内驱动持久队列。"""

import asyncio
from contextlib import suppress

from ghrah.agents.context_operations import CompactionJob
from ghrah.agents.directory import AgentRun
from ghrah.communication.records import RoomAddress
from ghrah.core import Core
from ghrah.errors import CoreError
from ghrah_kernel.kernel_client import KernelClient

from .project_model import ProjectTextModel
from .room_model_assets import RoomModelAssets


class ProjectExecution:
    """为每次被接纳的运行维护一个串行队列消费者。"""

    def __init__(
        self, core: Core, caller: KernelClient, tasks: asyncio.TaskGroup, assets: RoomModelAssets
    ) -> None:
        self._core, self._caller = core, caller
        self._group = tasks
        self._assets = assets
        self._models: dict[AgentRun, ProjectTextModel] = {}
        self._compactions: dict[AgentRun, tuple[CompactionJob, asyncio.Task[None]]] = {}
        self._tasks: dict[AgentRun, asyncio.Task[None]] = {}

    def start(self, run: AgentRun, domain: str, path: str) -> None:
        """当运行权限和工作目录都生效后开始领取。"""
        if run not in self._tasks:
            model = ProjectTextModel(self._caller, path, domain, run, self._assets)
            self._models[run] = model
            self._tasks[run] = self._group.create_task(self._consume(run, model))

    def start_compaction(
        self, run: AgentRun, session_id: str, room: RoomAddress | None, request_id: str
    ) -> tuple[dict, bool]:
        """持久受理压缩，并在被接纳实例的任务组里执行模型调用。"""
        job, value, changed = self._core.contexts.prepare(run, session_id, room, request_id)
        if job is not None:
            model = self._models.get(run)
            if model is None:
                self._core.contexts.fail(job, "MODEL_UNAVAILABLE")
                value = self._core.contexts.status(run.agent_id, session_id, request_id)
            else:
                task = self._group.create_task(self._core.contexts.compact(job, model))
                self._compactions[run] = (job, task)
        return value, changed

    async def stop(self, run: AgentRun) -> None:
        """撤回后取消运行中的模型调用并等待消费者退出。"""
        self._models.pop(run, None)
        consumer = self._tasks.pop(run, None)
        if consumer is not None:
            consumer.cancel()
        compaction = self._compactions.pop(run, None)
        if compaction is not None:
            job, task = compaction
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task
            self._core.contexts.fail(job, "CONTEXT_INTERRUPTED")
        if consumer is not None:
            with suppress(asyncio.CancelledError):
                await consumer

    async def close(self) -> None:
        """在 Core 数据根关闭前收束所有消费者。"""
        await asyncio.gather(*(self.stop(run) for run in tuple(self._tasks)))

    async def _consume(self, run: AgentRun, model: ProjectTextModel) -> None:
        while True:
            try:
                if await self._core.run_next(run, model) is None:
                    await asyncio.sleep(0.25)
            except CoreError as exc:
                if exc.code == "STALE_AGENT_RUN":
                    return
                if exc.code != "STALE_DELIVERY":
                    raise
