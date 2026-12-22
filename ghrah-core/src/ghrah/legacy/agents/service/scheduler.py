"""在 Core 运行实例的生存期内驱动持久队列。"""

import asyncio
from contextlib import suppress
from dataclasses import dataclass

from ghrah.legacy.agents.entity.branch_compaction_queue import BranchCompactionLease
from ghrah.legacy.agents.entity.directory import AgentRun
from ghrah.legacy.agents.entity.execution_policy import SlotLimits
from ghrah.legacy.agents.entity.managed_input import HumanInputPort
from ghrah.legacy.agents.entity.turn_contracts import ModelCandidate, ModelToolSupport
from ghrah.legacy.agents.service.ports import ToolModel
from ghrah.legacy.agents.service.turn_signal import TurnSignal
from ghrah.legacy.chat.actor import ModelError
from ghrah.legacy.communication.records import (
    DeliveryClaim,
    DeliveryRecord,
    DeliveryState,
    DeliveryView,
    TurnControlCommand,
    TurnRecord,
)
from ghrah.legacy.communication.turn_control import ControlAction
from ghrah.legacy.core import Core
from ghrah.legacy.errors import CoreError


class RunExecution[M: ToolModel]:
    """用本次运行的模型执行普通轮次和分支摘要。"""

    def __init__(self, core: Core, model: M, *, human_input: HumanInputPort | None = None) -> None:
        self._core = core
        self._model = model
        self._human_input = human_input

    async def probe(self, candidate: ModelCandidate) -> ModelToolSupport | None:
        """模型未提供可核验的能力修订时按保守策略领取。"""
        return None

    async def execute(self, claim: DeliveryClaim, signal: TurnSignal) -> None:
        """按领取时固定的配置推进一轮。"""
        await self._core.run_claim(claim, self._model, signal, human_input=self._human_input)

    async def compact(self, lease: BranchCompactionLease) -> None:
        """用本次运行的模型生成摘要。"""
        await self._core.branch_compactions.compact(lease, self._model)


@dataclass(frozen=True, slots=True)
class _Slot:
    claim: DeliveryClaim
    signal: TurnSignal
    task: asyncio.Task[None]


class AgentScheduler:
    """按 Agent 运行实例分配执行槽，统一调度对话、恢复和分支压缩。"""

    def __init__(
        self, core: Core, tasks: asyncio.TaskGroup, limits: SlotLimits = SlotLimits()
    ) -> None:
        self._core = core
        self._group = tasks
        self.limits = limits
        self._progress: dict[AgentRun, asyncio.Event] = {}
        self._model_tool_support: dict[AgentRun, ModelToolSupport] = {}
        self._branch_jobs: dict[AgentRun, dict[BranchCompactionLease, asyncio.Task[None]]] = {}
        self._tasks: dict[AgentRun, asyncio.Task[None]] = {}
        self._active: dict[AgentRun, dict[tuple[str, int], _Slot]] = {}
        self._notifications: dict[AgentRun, asyncio.Event] = {}

    def start(self, run: AgentRun, execution: RunExecution) -> None:
        """每个运行实例只启动一次队列消费。"""
        if run not in self._tasks:
            self._active[run] = {}
            self._branch_jobs[run] = {}
            self._notifications[run] = asyncio.Event()
            self._tasks[run] = self._group.create_task(self._consume(run, execution))
            self._tasks[run].add_done_callback(lambda _: self._signal_progress(run))

    def _signal_progress(self, run: AgentRun) -> None:
        if event := self._progress.pop(run, None):
            event.set()

    async def wait_delivery(self, run: AgentRun, delivery_id: str) -> DeliveryView:
        """等待指定投递结算或暂停。队首阻塞时返回排队状态。"""
        self.notify(run.agent_id)
        while True:
            turn = self._core.messages.delivery(run.agent_id, delivery_id)
            consumer = self._tasks.get(run)
            if (
                consumer is None
                or consumer.done()
                or turn.delivery.state
                not in (
                    DeliveryState.PENDING,
                    DeliveryState.RESUME_QUEUED,
                    DeliveryState.PROCESSING,
                )
            ):
                return turn
            await self._progress.setdefault(run, asyncio.Event()).wait()
            if not self._active.get(run) and not self._branch_jobs.get(run):
                return self._core.messages.delivery(run.agent_id, delivery_id)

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
        if changed:
            self.notify(agent_id)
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

    def notify(self, agent_id: str) -> None:
        """消息、答复或并发配置提交后唤醒该 Agent 的领取循环。"""
        for run, wake in self._notifications.items():
            if run.agent_id == agent_id:
                wake.set()

    def _local_deliveries(self, run: AgentRun) -> tuple[DeliveryRecord, ...]:
        return tuple(slot.claim.turn.delivery for slot in self._active.get(run, {}).values())

    async def stop(self, run: AgentRun) -> None:
        """先关闭新领取，再逐个取消并收束本实例的全部运行工作。"""
        consumer = self._tasks.pop(run, None)
        if consumer is not None:
            consumer.cancel()
            with suppress(asyncio.CancelledError):
                await consumer
        self._signal_progress(run)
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
        if active:
            await asyncio.gather(*active, return_exceptions=True)

    async def close(self) -> None:
        """在 Core 数据根关闭前收束所有消费者。"""
        await asyncio.gather(*(self.stop(run) for run in tuple(self._tasks)))

    async def _consume(self, run: AgentRun, execution: RunExecution) -> None:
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
                    evidence = await self._probe_model_tools(run, execution, tuple(branch_jobs))
                    claim = self._core.claim_work(
                        run,
                        self.limits,
                        local_deliveries=self._local_deliveries(run),
                        local_compactions=tuple(branch_jobs),
                        text_only_model=evidence,
                    )
                    if claim is None:
                        self._signal_progress(run)
                        break
                    if isinstance(claim, BranchCompactionLease):
                        task = self._group.create_task(execution.compact(claim))
                        branch_jobs[claim] = task
                        task.add_done_callback(lambda _, job=claim: compacted(job))
                        continue
                    key = (claim.turn.turn_id, claim.turn.delivery.execution_generation)
                    signal = TurnSignal()
                    task = self._group.create_task(self._execute(claim, execution, signal))
                    active[key] = _Slot(claim, signal, task)
                    task.add_done_callback(lambda _, key=key: released(key))
            except CoreError as exc:
                if exc.code == "STALE_AGENT_RUN":
                    return
                raise
            with suppress(TimeoutError):
                await asyncio.wait_for(wake.wait(), 0.25)

    async def _probe_model_tools(
        self, run: AgentRun, execution: RunExecution, jobs: tuple[BranchCompactionLease, ...]
    ) -> ModelToolSupport | None:
        self._model_tool_support.pop(run, None)
        candidate = self._core.model_candidate(run, self.limits, self._local_deliveries(run), jobs)
        if candidate is None:
            return None
        try:
            async with asyncio.timeout(2):
                evidence = await execution.probe(candidate)
        except ModelError, TimeoutError:
            return None
        if evidence is not None:
            self._model_tool_support[run] = evidence
        return evidence

    async def _execute(
        self, claim: DeliveryClaim, execution: RunExecution, signal: TurnSignal
    ) -> None:
        try:
            await execution.execute(claim, signal)
        except CoreError as exc:
            if exc.code not in ("STALE_AGENT_RUN", "STALE_DELIVERY"):
                raise
