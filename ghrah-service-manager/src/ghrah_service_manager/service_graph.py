# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""服务图的同步变更。图锁内只校验和提交，远端操作由各服务独立串行。"""

import asyncio
import secrets
from collections import defaultdict
from dataclasses import dataclass
from heapq import heapify, heappop, heappush
from itertools import count
from weakref import WeakValueDictionary

from ghrah_kernel.process_reconciliation import Launch

from .activation import Instance
from .manifest import Service
from .recovery import StartIntent


@dataclass(slots=True)
class Reservation:
    """从派生前到提交或撤销，始终占用同一批依赖实例。"""

    launch: Launch
    generation: int
    intent: StartIntent
    dependencies: dict[str, Instance]
    deadline: float
    instance: Instance | None = None
    operation: asyncio.Task | None = None
    cancelled: bool = False

    def cancel(self) -> None:
        """使迟到回执失效，打断本地等待，保留原派生请求的对账责任。"""
        if not self.cancelled:
            self.cancelled = True
            if self.operation is not None:
                self.operation.cancel()


class ServiceGraph:
    """实例、启动预留和退场边界的唯一记录。每个服务最多持有一把操作锁。"""

    def __init__(self, services: dict[str, Service], names: str | None) -> None:
        self.services = services
        self.names = names
        self.lock = asyncio.Lock()
        self.serial: WeakValueDictionary[str, asyncio.Lock] = WeakValueDictionary()
        self.running: dict[str, Instance] = {}
        self.reservations: dict[str, Reservation] = {}
        self.intents: dict[str, StartIntent] = {}
        self.stops: dict[str, asyncio.Task] = {}
        self.retiring: set[str] = set()
        self._generations = count(1)
        self.closing = False

    def operation_lock(self, key: str) -> asyncio.Lock:
        """持锁者和排队者都强引用同一把锁，最后一个使用者离开后允许回收。"""
        lock = self.serial.get(key)
        if lock is None:
            self.serial[key] = lock = asyncio.Lock()
        return lock

    def retryable_retirement(self, key: str) -> Instance | None:
        """仅允许接续已经退出且不再由监督者回收的原实例。"""
        instance = self.running.get(key)
        if instance and instance.phase == "stopping" and key not in self.retiring:
            return instance if instance.status["reaped"] else None
        return None

    def reserve(self, key: str, intent: StartIntent) -> Reservation:
        """在首次远端等待前固定依赖的精确实例和本次启动身份。"""
        if self.closing or self.intents.get(key) is not intent:
            raise RuntimeError(f"服务启动已取消：{key}")
        if key in self.retiring or key in self.running or key in self.reservations:
            raise RuntimeError(f"服务尚未退场：{key}")
        dependencies = self.services[key].dependencies
        missing = [
            dep
            for dep in dependencies
            if dep not in self.running or self.running[dep].phase != "ready"
        ]
        if missing:
            raise ValueError(f"{key} 缺少就绪依赖：{', '.join(sorted(missing))}")
        reservation = Reservation(
            Launch(key, secrets.token_hex(16)),
            next(self._generations),
            intent,
            {dep: self.running[dep] for dep in dependencies},
            asyncio.get_running_loop().time() + self.services[key].start_policy.timeout_ms / 1000,
        )
        self.reservations[key] = reservation
        return reservation

    def check(self, key: str) -> None:
        """即使远端吞掉取消，迟到回执也不能继续接纳、发布或提交。"""
        work = self.reservations.get(key)
        if (
            self.closing
            or work is None
            or work.cancelled
            or self.intents.get(key) is not work.intent
        ):
            raise RuntimeError(f"服务启动已取消：{key}")
        if asyncio.get_running_loop().time() >= work.deadline:
            raise TimeoutError
        for dep, expected in work.dependencies.items():
            if self.running.get(dep) is not expected or expected.phase != "ready":
                raise RuntimeError(f"启动依赖已失效：{dep}")

    def attach(self, work: Reservation, status: dict) -> Instance:
        """先接管已创建的域，随后即使预留失效也能精确清理。"""
        key = work.launch.service
        instance = Instance(work.launch.check(status), generation=work.generation)
        work.instance = self.running[key] = instance
        self.check(key)
        return instance

    def commit(self, work: Reservation) -> Instance:
        """一次提交就绪和释放预留，依赖关系由运行实例继续维持。"""
        key = work.launch.service
        self.check(key)
        instance = self.running[key]
        if (
            self.reservations[key] is not work
            or instance is not work.instance
            or instance.generation != work.generation
            or instance.launch != work.launch
            or instance.phase != "starting"
        ):
            raise RuntimeError(f"启动实例已失效：{key}")
        instance.phase = "ready"
        del self.reservations[key]
        return instance

    def check_stop(self, key: str, pending: set[str]) -> None:
        """运行中、正在派生和未核清的使用者均阻止单独停止依赖。"""
        if key == self.names:
            raise ValueError("运行期禁止单独停止命名根")
        users = self.running.keys() | self.reservations.keys() | pending
        dependents = sorted(name for name in users if key in self.services[name].dependencies)
        if dependents:
            raise ValueError(f"{key} 仍有运行中的依赖者：{', '.join(dependents)}")

    def begin_shutdown(self) -> None:
        """立即阻止新作业并唤醒已有作业，保留任务引用供关机等待。"""
        self.closing = True
        for intent in self.intents.values():
            if intent.recovery.wake is not None:
                intent.recovery.wake.set()
        for work in self.reservations.values():
            work.cancel()

    def invalidate(self, key: str) -> None:
        """切断激活和退避，拒绝后续依赖此实例的启动。"""
        intent = self.intents.pop(key, None)
        if intent is not None and intent.recovery.wake is not None:
            intent.recovery.wake.set()
        if work := self.reservations.get(key):
            work.cancel()
        if instance := self.running.get(key):
            instance.phase = "stopping"

    def detach(self, key: str, instance: Instance) -> None:
        """只能移除已确认退出的原域。"""
        if self.running.get(key) is not instance or not instance.status["reaped"]:
            raise RuntimeError(f"未确认服务退出：{key}")
        del self.running[key]

    def retire_dependents(self, lost: dict[str, dict]) -> list[str]:
        """在同一时点使失效域及其所有使用者退场，包含尚未拿到域的启动。"""
        users = defaultdict(list)
        for key in self.running.keys() | self.reservations.keys():
            for dependency in self.services[key].dependencies:
                users[dependency].append(key)
        pending = list(lost)
        affected = set(lost)
        while pending:
            for user in users[pending.pop()]:
                if user not in affected:
                    affected.add(user)
                    pending.append(user)
        order = self.removal_order(affected)
        for key in order:
            if instance := self.running.get(key):
                if key in lost:
                    instance.status = lost[key]
                instance.phase = "stopping"
            if work := self.reservations.get(key):
                work.cancel()
        self.retiring.update(affected)
        return order

    def removal_order(self, keys: set[str]) -> list[str]:
        """先撤使用者再撤依赖，互不依赖时优先撤后启动者，命名根最后退出。"""

        def priority(key: str) -> tuple[int, str]:
            if key == self.names:
                return (1, key)
            record = self.running.get(key) or self.reservations[key]
            return (-record.generation, key)

        users = dict.fromkeys(keys, 0)
        for key in keys:
            for dependency in self.services[key].dependencies:
                if dependency in users:
                    users[dependency] += 1
        leaves = [priority(key) for key, count in users.items() if not count]
        heapify(leaves)
        order = []
        while leaves:
            _, key = heappop(leaves)
            order.append(key)
            for dependency in self.services[key].dependencies:
                if dependency in users:
                    users[dependency] -= 1
                    if not users[dependency]:
                        heappush(leaves, priority(dependency))
        if len(order) != len(keys):
            raise RuntimeError("服务依赖成环")
        return order
