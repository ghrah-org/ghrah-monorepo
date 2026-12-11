"""在 Core 运行实例的生存期内驱动持久队列。"""

import asyncio
from contextlib import suppress
from dataclasses import dataclass
from functools import partial

from ghrah.agents.branch_compaction_queue import BranchCompactionLease
from ghrah.agents.context_operations import CompactionJob
from ghrah.agents.directory import AgentRun
from ghrah.agents.execution_policy import MAX_TURN_SLOTS, SlotLimits
from ghrah.agents.turn_contracts import ModelToolSupport
from ghrah.agents.turn_executor import TurnSignal
from ghrah.agents.turn_state import ExecutionCheckpoint
from ghrah.chat.actor import ModelError
from ghrah.communication.records import (
    DeliveryClaim,
    DeliveryRecord,
    RoomAddress,
    TurnControlCommand,
    TurnRecord,
)
from ghrah.communication.turn_control import ControlAction
from ghrah.core import Core
from ghrah.errors import CoreError
from ghrah_kernel.kernel_client import KernelClient

from .manager_contract import TURN_ADMISSION
from .model_inputs import ProjectModelInputs
from .project_model import ProjectTextModel
from .provider_calls import call_provider
from .room_messages import INPUT_KINDS
from .room_model_assets import RoomModelAssets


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
        model_inputs: ProjectModelInputs,
        slots: int = 1,
        max_slots: int = MAX_TURN_SLOTS,
    ) -> None:
        self._core, self._caller = core, caller
        self._group = tasks
        self._assets = assets
        self._model_inputs = model_inputs
        self.limits = SlotLimits(default=slots, maximum=max_slots)
        self._models: dict[AgentRun, ProjectTextModel] = {}
        self._model_tool_support: dict[AgentRun, ModelToolSupport] = {}
        self._compactions: dict[AgentRun, tuple[CompactionJob, asyncio.Task[None]]] = {}
        self._branch_jobs: dict[AgentRun, dict[BranchCompactionLease, asyncio.Task[None]]] = {}
        self._tasks: dict[AgentRun, asyncio.Task[None]] = {}
        self._active: dict[AgentRun, dict[tuple[str, int], _Slot]] = {}
        self._notifications: dict[AgentRun, asyncio.Event] = {}

    def start(self, run: AgentRun, domain: str, path: str, project_id: str) -> None:
        """在运行实例获得接纳后开始领取。"""
        if run not in self._tasks:
            endpoint = self._core.agents.get(run.agent_id).model_endpoint
            model = ProjectTextModel(
                self._caller,
                path,
                domain,
                run,
                self._assets,
                endpoint,
                model_inputs=self._model_inputs,
            )
            self._models[run] = model
            self._active[run] = {}
            self._branch_jobs[run] = {}
            self._notifications[run] = asyncio.Event()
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

    def scheduling_status(self, run: AgentRun) -> tuple[int, str | None]:
        """读取 Agent 队列状态并计入正在收尾的领取。"""
        return self._core.scheduling_status(
            run,
            self.limits,
            self._local_deliveries(run),
            tuple(self._branch_jobs.get(run, {})),
            text_only_model=self._model_tool_support.get(run),
        )

    def policy_changed(self, agent_id: str) -> None:
        """并发配置提交后唤醒该 Agent 的领取循环。"""
        for run, wake in self._notifications.items():
            if run.agent_id == agent_id:
                wake.set()

    def _local_deliveries(self, run: AgentRun) -> tuple[DeliveryRecord, ...]:
        return tuple(slot.claim.turn.delivery for slot in self._active.get(run, {}).values())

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
                active = tuple(slot.task for slot in self._active[run].values()) + tuple(
                    self._branch_jobs[run].values()
                )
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
        self._notifications.pop(run, None)
        self._model_tool_support.pop(run, None)
        active = tuple(slot.task for slot in self._active.pop(run, {}).values())
        for task in active:
            task.cancel()
        branch_jobs = self._branch_jobs.pop(run, {})
        for task in branch_jobs.values():
            task.cancel()
        if branch_jobs:
            await asyncio.gather(*branch_jobs.values(), return_exceptions=True)
            for job in branch_jobs:
                self._core.branch_compactions.fail(job, "CONTEXT_INTERRUPTED")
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
        branch_jobs = self._branch_jobs[run]
        wake = self._notifications[run]

        def released(key: tuple[str, int]) -> None:
            active.pop(key)
            wake.set()

        def compacted(job: BranchCompactionLease) -> None:
            if self._branch_jobs.get(run) is branch_jobs:
                branch_jobs.pop(job)
                wake.set()

        while True:
            wake.clear()
            try:
                while True:
                    evidence = await self._probe_model_tools(run, model, tuple(branch_jobs))
                    claim = self._core.claim_work(
                        run,
                        self.limits,
                        local_deliveries=self._local_deliveries(run),
                        local_compactions=tuple(branch_jobs),
                        text_only_model=evidence,
                    )
                    if claim is None:
                        break
                    if isinstance(claim, BranchCompactionLease):
                        task = self._group.create_task(
                            self._core.branch_compactions.compact(
                                claim,
                                model.for_compaction(claim.model_endpoint, claim.model_options),
                                partial(self._check_branch_compaction, claim, project_id),
                            )
                        )
                        branch_jobs[claim] = task
                        task.add_done_callback(lambda _, job=claim: compacted(job))
                        continue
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

    async def _probe_model_tools(
        self, run: AgentRun, model: ProjectTextModel, jobs: tuple[BranchCompactionLease, ...]
    ) -> ModelToolSupport | None:
        self._model_tool_support.pop(run, None)
        candidate = self._core.model_candidate(run, self.limits, self._local_deliveries(run), jobs)
        if candidate is None:
            return None
        endpoint = model.for_tool_probe(candidate.endpoint, candidate.tools_override)
        try:
            async with asyncio.timeout(2):
                revision = await endpoint.prepare(None)
        except ModelError, TimeoutError:
            return None
        evidence = ModelToolSupport(candidate, revision, endpoint.supports_tool_calls)
        self._model_tool_support[run] = evidence
        return evidence

    async def _check_branch_compaction(self, lease: BranchCompactionLease, project_id: str) -> None:
        await self._require_admission(
            project_id,
            lease.run.agent_id,
            lease.session_id,
            lease.room_scope[1] if lease.room_scope else None,
        )

    async def _execute(
        self, claim: DeliveryClaim, model: ProjectTextModel, signal: TurnSignal, project_id: str
    ) -> None:
        try:
            if claim.checkpoint is not None and not await self._check_resume(
                claim, project_id, claim.checkpoint
            ):
                return
            await self._core.run_claim(
                claim,
                model,
                signal,
                human_input=partial(self._room_input_available, claim, project_id),
            )
        except CoreError as exc:
            if exc.code not in ("STALE_AGENT_RUN", "STALE_DELIVERY"):
                raise

    async def _admission(self, claim: DeliveryClaim, project_id: str) -> dict:
        turn = claim.turn
        room = turn.message.room
        return await self._read_admission(
            project_id,
            claim.run.agent_id,
            turn.delivery.session_id,
            room.room_id if room else None,
        )

    async def _room_input_available(self, claim: DeliveryClaim, project_id: str, kind: str) -> bool:
        if claim.turn.message.room is None or kind not in INPUT_KINDS:
            return False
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
                if exc.code == "PROVIDER_UNAVAILABLE"
                else exc.code,
            )
            return False
        return True

    async def _require_admission(
        self,
        project_id: str,
        agent_id: str,
        session_id: str,
        room_id: str | None,
    ) -> None:
        result = await self._read_admission(project_id, agent_id, session_id, room_id)
        if result.get("admitted") is not True:
            raise CoreError("TURN_ADMISSION_UNAVAILABLE", "无法核实分支执行权限")

    async def _read_admission(
        self, project_id: str, agent_id: str, session_id: str, room_id: str | None
    ) -> dict:
        return await call_provider(
            self._caller,
            f"/scheme/project/default/projects/{project_id}/agents/{agent_id}",
            TURN_ADMISSION,
            {"session_id": session_id, "room_id": room_id},
            timeout_ms=2000,
        )
