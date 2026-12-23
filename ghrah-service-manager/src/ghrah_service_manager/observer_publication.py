# SPDX-License-Identifier: Apache-2.0
"""按发布者、网关和登记代次协调 Observer 界面登记。"""

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from itertools import count

from .activation import Instance
from .manifest import Service
from .recovery import retryable

Hook = Callable[[str, str, dict, Instance], Awaitable[dict]]


@dataclass(slots=True)
class Registration:
    """当前仍有资格发布的一对精确域。"""

    service: str
    publisher: Instance
    target: str
    observer: Instance
    generation: int
    phase: str = "publishing"
    error: str | None = None
    task: asyncio.Task | None = None
    withdrawn: bool = False
    withdrawal: asyncio.Task[bool] | None = None

    def admission(self) -> dict:
        """当前代次在目标 Observer 中的接纳身份。"""
        return {
            "service": self.service,
            "domain_id": self.publisher.domain_id,
            "generation": self.generation,
        }


class ObserverPublications:
    """独立推进 UI 发布，Manager 通过及时通知维护精确活动实例。"""

    status_key = "observer_publication"
    admit_action = "admit"
    publish_action = "publish_ui"
    withdraw_action = "withdraw"

    def __init__(self, targets: dict[str, str], hook: Hook) -> None:
        self.targets = targets.copy()
        self._hook = hook
        self._ready: dict[str, Instance] = {}
        self._jobs: dict[str, Registration] = {}
        self._retiring: dict[str, Registration] = {}
        self._tasks: set[asyncio.Task] = set()
        self._generation = count(1)
        self._closing = False

    def _schedule[T](self, operation: Awaitable[T]) -> asyncio.Task[T]:
        task = asyncio.create_task(operation)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    def ready(self, key: str, instance: Instance) -> None:
        """业务就绪后，为已具备两侧实例的声明安排登记。"""
        if self._closing or (key not in self.targets and key not in self.targets.values()):
            return
        self._ready[key] = instance
        for publisher, observer in self.targets.items():
            if (
                key in (publisher, observer)
                and publisher not in self._jobs
                and publisher in self._ready
                and observer in self._ready
            ):
                job = Registration(
                    publisher,
                    self._ready[publisher],
                    observer,
                    self._ready[observer],
                    next(self._generation),
                )
                self._jobs[publisher] = job
                job.task = self._schedule(self._publish(job))

    def retire(self, key: str, instance: Instance) -> list[asyncio.Task[bool]]:
        """终止属于退场域的登记作业，并向仍活动的目标精确撤回。"""
        if self._ready.get(key) is not instance:
            pending = self._retiring.get(instance.domain_id)
            if pending is not None and pending.publisher is instance:
                if pending.withdrawal and not pending.withdrawal.done():
                    return []
                return [self._retry_withdrawal(pending)]
            return []
        withdrawals = []
        del self._ready[key]
        for publisher, job in tuple(self._jobs.items()):
            if key not in (job.service, job.target):
                continue
            del self._jobs[publisher]
            if job.task is not None:
                job.task.cancel()
            if key == job.service and not job.withdrawn:
                self._retiring[instance.domain_id] = job
                withdrawals.append(self._retry_withdrawal(job))
        return withdrawals

    def _retry_withdrawal(self, job: Registration) -> asyncio.Task[bool]:
        async def finish() -> bool:
            if not await self._withdraw(job):
                raise RuntimeError(f"{job.target} {job.error}")
            self._retiring.pop(job.publisher.domain_id, None)
            return True

        if job.withdrawal and job.withdrawal in job.publisher.withdrawals:
            job.publisher.withdrawals.remove(job.withdrawal)
            if not job.withdrawal.cancelled():
                job.withdrawal.exception()
        job.withdrawal = self._schedule(finish())
        return job.withdrawal

    async def _call(self, key: str, action: str, arguments: dict, instance: Instance) -> dict:
        async with asyncio.timeout(3):
            return await self._hook(key, action, arguments, instance)

    async def _publish(self, job: Registration) -> None:
        for attempt in range(3):
            if self._jobs.get(job.service) is not job:
                return
            try:
                await self._call(job.target, self.admit_action, job.admission(), job.observer)
                # 远端可能在取消后才返回，不能再借旧接纳启动发布。
                if self._jobs.get(job.service) is not job or self._closing:
                    return
                await self._call(
                    job.service,
                    self.publish_action,
                    self._publication_args(job),
                    job.publisher,
                )
            except (OSError, RuntimeError, ValueError) as exc:
                if self._jobs.get(job.service) is not job or self._closing:
                    return
                if not retryable(exc) or attempt == 2:
                    job.error = str(exc) or "组件登记超时"
                    job.phase = "failed"
                    await self._withdraw(job)
                    return
                await asyncio.sleep(0.25 * (attempt + 1))
            else:
                if self._jobs.get(job.service) is job and not self._closing:
                    job.phase = "published"
                return

    def _publication_args(self, job: Registration) -> dict:
        return {"observer_domain": job.observer.domain_id, "generation": job.generation}

    async def _withdraw(self, job: Registration) -> bool:
        for attempt in range(3):
            if job.withdrawn or self._ready.get(job.target) is not job.observer:
                return True
            try:
                await self._call(job.target, self.withdraw_action, job.admission(), job.observer)
                job.withdrawn = True
                return True
            except (OSError, RuntimeError, ValueError) as exc:
                if not retryable(exc) or attempt == 2:
                    job.error = f"{job.error or '组件发布已撤销'}，撤回反馈：{exc}"
                    return False
                await asyncio.sleep(0.25 * (attempt + 1))
        return False

    def status(self, key: str) -> dict:
        """显示当前 UI 发布状态，与业务实例阶段保持独立。"""
        target = self.targets.get(key)
        if target is None:
            return {}
        job = self._jobs.get(key)
        return {
            self.status_key: {
                "target": target,
                "phase": job.phase if job else "waiting",
                "domain_id": job.observer.domain_id if job else None,
                "error": job.error if job else None,
            }
        }

    async def initial(self) -> None:
        """为已具备两侧实例的首轮登记提供有限等待。"""
        if self._tasks:
            await asyncio.wait(tuple(self._tasks), timeout=6)

    def freeze(self) -> None:
        """停止发布重试，保留已经接纳的实例和在途撤回。"""
        if not self._closing:
            self._closing = True
            for job in self._jobs.values():
                if job.task is not None:
                    job.task.cancel()

    async def withdraw_all(self) -> None:
        """两端仍在时按原接纳代次撤回，失败不阻止其他实例收尾。"""
        self.freeze()
        await asyncio.gather(*self._tasks, return_exceptions=True)

        # 仅排除内核已确认回收的那一代宿主。仍存活或仅断线时必须保留撤回责任。
        for key, instance in tuple(self._ready.items()):
            if instance.status["reaped"]:
                del self._ready[key]
        # 软依赖的宿主可能先退出，故先并行撤回，再由每个发布者核对结果。
        tasks = []
        for job in (*self._jobs.values(), *self._retiring.values()):
            task = self._retry_withdrawal(job)
            job.publisher.withdrawals.append(task)
            tasks.append(task)
        self._jobs.clear()
        self._retiring.clear()
        await asyncio.gather(*tasks, return_exceptions=True)

    async def close(self) -> None:
        """停止新的登记并等待本地任务结束，断线时不再发起远端调用。"""
        self._closing = True
        tasks = tuple(self._tasks)
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._jobs.clear()
        self._ready.clear()
        self._retiring.clear()


class ExecutorPublications(ObserverPublications):
    """在 Core 与发布者分别就绪后协调执行器登记。"""

    status_key = "executor_publication"
    admit_action = "admit_executor"
    publish_action = "publish_executor"
    withdraw_action = "withdraw_executor"

    def _publication_args(self, job: Registration) -> dict:
        return {}


class ServicePublications:
    """在同一生命周期边界推进界面和执行器登记。"""

    def __init__(self, services: dict[str, Service], hook: Hook) -> None:
        self._ui = ObserverPublications(
            {
                key: service.observer_target
                for key, service in services.items()
                if service.observer_target
            },
            hook,
        )
        self._executors = ExecutorPublications(
            {
                key: service.executor_target
                for key, service in services.items()
                if service.executor_target
            },
            hook,
        )

    def ready(self, key: str, instance: Instance) -> None:
        """通知两类发布协调器一个实例已经就绪。"""
        self._ui.ready(key, instance)
        self._executors.ready(key, instance)

    def retire(self, key: str, instance: Instance) -> list[asyncio.Task[bool]]:
        """从两类发布协调器撤下精确实例。"""
        return self._ui.retire(key, instance) + self._executors.retire(key, instance)

    def status(self, key: str) -> dict:
        """读取服务的登记状态。"""
        return self._ui.status(key) | self._executors.status(key)

    async def initial(self) -> None:
        """等待两类首轮登记结算。"""
        await asyncio.gather(self._ui.initial(), self._executors.initial())

    async def withdraw_all(self) -> None:
        """在服务图退场前核对界面和执行器的撤回结果。"""
        await asyncio.gather(self._ui.withdraw_all(), self._executors.withdraw_all())

    def freeze(self) -> None:
        """关闭两种登记入口，避免停机排空期间重新发布。"""
        self._ui.freeze()
        self._executors.freeze()

    async def close(self) -> None:
        """收束运行期登记任务。"""
        await asyncio.gather(self._ui.close(), self._executors.close())
