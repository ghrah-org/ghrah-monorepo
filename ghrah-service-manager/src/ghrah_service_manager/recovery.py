# SPDX-License-Identifier: Apache-2.0
"""普通服务的单次启动期限和本次运行内的自动恢复预算。"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from ghrah_kernel.client import RemoteError

if TYPE_CHECKING:
    from .services import ServiceManager

_TRANSIENT = {
    "DEADLINE_EXCEEDED",
    "DOMAIN_RETIRED",
    "ENDPOINT_LOST",
    "PROVIDER_UNAVAILABLE",
    "STALE_REFERENCE",
    "TIMEOUT",
    "WAIT_TIMEOUT",
}


@dataclass(frozen=True, slots=True)
class StartPolicy:
    """由安装代选定的启动与恢复策略。"""

    timeout_ms: int = 30000
    delay_ms: int = 1000
    max_attempts: int = 0
    reset_after_ms: int = 60000

    @classmethod
    def from_plan(cls, lifecycle: dict, restart: dict) -> StartPolicy:
        """在预检和启动时都校验数值、字段和默认值。"""
        if not isinstance(lifecycle, dict) or lifecycle.keys() - {"start_timeout_ms"}:
            raise ValueError("lifecycle: 启动期限声明无效")
        if not isinstance(restart, dict) or restart.get("policy") not in ("never", "on-failure"):
            raise ValueError("restart: 需要 never 或 on-failure")
        supported = {"policy", "delay_ms", "max_attempts", "reset_after_ms"}
        if restart.keys() - supported or (restart["policy"] == "never" and len(restart) != 1):
            raise ValueError("restart: 重试参数与策略不符")
        values = (lifecycle.get("start_timeout_ms", 30000),) + tuple(
            restart.get(key, default)
            for key, default in (("delay_ms", 1000), ("max_attempts", 3), ("reset_after_ms", 60000))
        )
        if any(type(value) is not int or value <= 0 for value in values):
            raise ValueError("服务启动与重试参数须为正整数")
        timeout, delay, attempts, reset = values
        return cls(timeout, delay, attempts if restart["policy"] == "on-failure" else 0, reset)


def retryable(error: BaseException) -> bool:
    """只对可核对的暂时性故障安排自动重试。"""
    if isinstance(error, RemoteError):
        return error.code in _TRANSIENT
    return isinstance(error, (TimeoutError, ConnectionError))


@dataclass(slots=True)
class Recovery:
    """一个逻辑服务的连续重试状态。"""

    attempts: int = 0
    ready_at: float | None = None
    next_at: float | None = None
    last_error: str | None = None
    wake: asyncio.Event | None = None

    def mark_failure(self, policy: StartPolicy, reason: str) -> None:
        """只在旧业务域稳定存活达到要求时重置预算。"""
        now = asyncio.get_running_loop().time()
        if self.ready_at is not None and (now - self.ready_at) * 1000 >= policy.reset_after_ms:
            self.attempts = 0
        self.ready_at = None
        self.last_error = reason

    async def backoff(self, policy: StartPolicy) -> bool:
        """在图锁外等待，停止请求打断退避。"""
        if self.attempts >= policy.max_attempts:
            return False
        delay = policy.delay_ms / 1000
        self.wake = asyncio.Event()
        self.next_at = asyncio.get_running_loop().time() + delay
        try:
            async with asyncio.timeout(delay):
                await self.wake.wait()
        except TimeoutError:
            return True
        finally:
            self.wake = None
            self.next_at = None
        return False

    def snapshot(self) -> dict:
        """投影运行期重试状态，等待时间使用单调时钟。"""
        remaining = (
            max(0, round((self.next_at - asyncio.get_running_loop().time()) * 1000))
            if self.next_at is not None
            else None
        )
        return {
            "restart_attempts": self.attempts,
            "next_retry_in_ms": remaining,
            "last_failure": self.last_error,
        }


@dataclass(eq=False, slots=True)
class StartIntent:
    """一次运行意图跨越多次进程尝试，以对象身份区分停止前后的作业。"""

    recovery: Recovery = field(default_factory=Recovery)
    task: asyncio.Task[dict] | None = None

    def check(self, manager: ServiceManager, key: str) -> None:
        """未开始、退避中及等待图锁的旧作业均不得提交。"""
        if manager._closing or manager._intents.get(key) is not self:
            raise RuntimeError(f"服务启动已取消：{key}")


async def start_job(
    manager: ServiceManager,
    key: str,
    intent: StartIntent,
    recovering: bool,
    agent: dict | None = None,
) -> dict:
    """同一意图下串行执行首次启动和后续重试。"""
    recovery = intent.recovery
    automatic = recovering
    try:
        if agent is not None:
            changed = await manager._start_instance(key, agent=agent, intent=intent)
            return manager._view.status(key, changed=changed)
        policy = manager.services[key].start_policy
        while True:
            intent.check(manager, key)
            if automatic:
                if not await recovery.backoff(policy):
                    raise RuntimeError(recovery.last_error or f"服务恢复已取消：{key}")
                intent.check(manager, key)
            try:
                changed = await manager._start_instance(key, intent=intent, automatic=automatic)
            except (ValueError, RuntimeError, OSError) as exc:
                if manager._intents.get(key) is not intent or manager._closing:
                    raise
                recovery.mark_failure(policy, manager.failed.get(key) or str(exc))
                if (
                    not retryable(exc)
                    or key in manager._running
                    or key in manager._reconciliation.pending
                    or manager._desired.get(key) != "running"
                    or recovery.attempts >= policy.max_attempts
                ):
                    if retryable(exc) and recovery.attempts:
                        raise RuntimeError(
                            f"{key} 启动失败，自动重试 {recovery.attempts} 次："
                            f"{recovery.last_error}"
                        ) from exc
                    raise
                automatic = True
            else:
                if changed:
                    recovery.ready_at = asyncio.get_running_loop().time()
                return {**manager._view.runtime(key), "changed": changed}
    finally:
        if intent.task is asyncio.current_task():
            intent.task = None
