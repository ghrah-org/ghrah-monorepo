"""在 Core 运行实例的生存期内驱动持久队列。"""

import asyncio
from contextlib import suppress
from dataclasses import dataclass
from functools import partial

from ghrah.agents.context_operations import CompactionJob
from ghrah.agents.directory import AgentRun
from ghrah.agents.turn_executor import TurnSignal
from ghrah.agents.turn_state import ExecutionCheckpoint
from ghrah.communication.records import DeliveryClaim, RoomAddress, TurnControlCommand, TurnRecord
from ghrah.communication.turn_control import ControlAction
from ghrah.core import Core
from ghrah.errors import CoreError
from ghrah_kernel.kernel_client import KernelClient

from ..agent_manager_contract import TURN_ADMISSION
from .project_model import ProjectTextModel
from .room_model_assets import RoomModelAssets
from .workspace import call_provider


@dataclass(frozen=True, slots=True)
class _Slot:
    claim: DeliveryClaim
    signal: TurnSignal
    task: asyncio.Task[None]


class ProjectExecution:
    """为每次被接纳的实例管理受槽位限制的分支领取。"""

    def __init__(
        self,
        core: Core,
        caller: KernelClient,
        tasks: asyncio.TaskGroup,
        assets: RoomModelAssets,
        slots: int = 1,
    ) -> None:
        self._core, self._caller = core, caller
        self._group = tasks
        self._assets = assets
        if type(slots) is not int or slots not in (1, 2):
            raise ValueError("turn_slots 必须为 1 或 2")
        self.slots = slots
        self._models: dict[AgentRun, ProjectTextModel] = {}
        self._compactions: dict[AgentRun, tuple[CompactionJob, asyncio.Task[None]]] = {}
        self._tasks: dict[AgentRun, asyncio.Task[None]] = {}
        self._active: dict[AgentRun, dict[tuple[str, int], _Slot]] = {}

    def start(self, run: AgentRun, domain: str, path: str, project_id: str) -> None:
        """当运行权限和工作目录都生效后开始领取。"""
        if run not in self._tasks:
            endpoint = self._core.agents.get(run.agent_id).model_endpoint
            model = ProjectTextModel(self._caller, path, domain, run, self._assets, endpoint)
            self._models[run] = model
            self._active[run] = {}
            self._tasks[run] = self._group.create_task(self._consume(run, model, project_id))

    def control(
        self, agent_id: str, command: TurnControlCommand, action: ControlAction
    ) -> tuple[TurnRecord, bool]:
        """先登记控制请求，再向本地的同一领取发送信号。"""
        turn, changed = self._core.messages.controls.request(agent_id, command, action)
        if changed and command.instance_id is not None:
            slots = self._active.get(AgentRun(agent_id, command.instance_id), {})
            slot = slots.get((command.turn_id, command.generation))
            if slot is not None and action == "hard":
                slot.signal.hard_pause()
            if slot is not None and action == "abort":
                slot.task.cancel()
        return turn, changed

    def occupied(self, run: AgentRun) -> int:
        """计入正在收尾且尚未释放的本地槽。"""
        return len(self._active.get(run, {}))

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
                active = tuple(slot.task for slot in self._active[run].values())
                task = self._group.create_task(self._compact(job, model, active))
                self._compactions[run] = (job, task)
        return value, changed

    async def stop(self, run: AgentRun) -> None:
        """先关闭新领取，再逐个取消并收束本实例的全部运行工作。"""
        self._models.pop(run, None)
        consumer = self._tasks.pop(run, None)
        if consumer is not None:
            consumer.cancel()
            with suppress(asyncio.CancelledError):
                await consumer
        active = tuple(slot.task for slot in self._active.pop(run, {}).values())
        for task in active:
            task.cancel()
        compaction = self._compactions.pop(run, None)
        if compaction is not None:
            job, task = compaction
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task
            self._core.contexts.fail(job, "CONTEXT_INTERRUPTED")
        if active:
            await asyncio.gather(*active, return_exceptions=True)

    async def close(self) -> None:
        """在 Core 数据根关闭前收束所有消费者。"""
        await asyncio.gather(*(self.stop(run) for run in tuple(self._tasks)))

    async def _compact(
        self, job: CompactionJob, model: ProjectTextModel, active: tuple[asyncio.Task[None], ...]
    ) -> None:
        if active:
            await asyncio.wait(active)
        await self._core.contexts.compact(job, model)

    async def _consume(self, run: AgentRun, model: ProjectTextModel, project_id: str) -> None:
        active = self._active[run]
        wake = asyncio.Event()

        def released(key: tuple[str, int]) -> None:
            active.pop(key)
            wake.set()

        while True:
            try:
                while len(active) < self.slots:
                    deliveries = tuple(slot.claim.turn.delivery for slot in active.values())
                    if any(delivery.exclusive for delivery in deliveries):
                        break
                    claim = self._core.claim_next(
                        run, self.slots, local_branches=tuple(d.branch_id for d in deliveries)
                    )
                    if claim is None:
                        break
                    key = (claim.turn.turn_id, claim.turn.delivery.execution_generation)
                    signal = TurnSignal()
                    task = self._group.create_task(
                        self._execute(claim, model.for_claim(claim), signal, project_id)
                    )
                    active[key] = _Slot(claim, signal, task)
                    task.add_done_callback(lambda _, key=key: released(key))
            except CoreError as exc:
                if exc.code == "STALE_AGENT_RUN":
                    return
                raise
            with suppress(TimeoutError):
                await asyncio.wait_for(wake.wait(), 0.25)
            wake.clear()

    async def _execute(
        self, claim: DeliveryClaim, model: ProjectTextModel, signal: TurnSignal, project_id: str
    ) -> None:
        try:
            if claim.checkpoint is not None and not await self._check_resume(
                claim, project_id, claim.checkpoint
            ):
                return
            await self._core.run_claim(
                claim, model, signal, human_input=partial(self._can_ask, claim, project_id)
            )
        except CoreError as exc:
            if exc.code not in ("STALE_AGENT_RUN", "STALE_DELIVERY"):
                raise

    async def _admission(self, claim: DeliveryClaim, project_id: str) -> dict:
        turn = claim.turn
        room = turn.message.room
        path = f"/scheme/project/default/projects/{project_id}/agents/{claim.run.agent_id}"
        return await call_provider(
            self._caller,
            path,
            TURN_ADMISSION,
            {"session_id": turn.delivery.session_id, "room_id": room.room_id if room else None},
            timeout_ms=2000,
        )

    async def _can_ask(self, claim: DeliveryClaim, project_id: str) -> bool:
        try:
            return (await self._admission(claim, project_id)).get("human_input") is True
        except CoreError:
            return False

    async def _check_resume(self, claim: DeliveryClaim, project_id: str, checkpoint: str) -> bool:
        try:
            result = await self._admission(claim, project_id)
            if result.get("admitted") is not True:
                raise CoreError("TURN_ADMISSION_UNAVAILABLE", "无法核实轮次继续权限")
        except CoreError as exc:
            self._core.messages.controls.suspend(
                claim,
                self._core.action_chains.head(claim.turn),
                ExecutionCheckpoint.decode(checkpoint),
                reason="TURN_ADMISSION_UNAVAILABLE"
                if exc.code == "WORKSPACE_UNAVAILABLE"
                else exc.code,
            )
            return False
        return True
